"""Team invitations: the team's side (workspace routes) and the invited
person's side (the page at /join#<secret>).

The secret arrives in the POST body; the page reads it from the URL fragment,
which browsers never send to a server. Rules: app/services/invitations.py.
"""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import start_session
from app.config import settings
from app.core.dependencies import APPROVER_ROLES, client_ip, get_current_user, get_workspace_member, require_role
from app.core.rate_limit import (
    invitation_rate_limit, public_decide_rate_limit, record_invalid_token, workspace_rate_limit,
)
from app.core.security import hash_password_async
from app.db.session import get_db
from app.models import AuditAction, User
from app.schemas.invitations import (
    InvitationCreate, InvitationDecline, InvitationJoin, InvitationJoined, InvitationList, InvitationRow,
    InvitationToken, InvitationView,
)
from app.schemas.schemas import AuthResponse, MessageResponse
from app.services import email as mailer
from app.services import invitations
from app.services.approval_links import LinkProblem
from app.services.audit import record_audit_event
from app.services.platform_settings import get_setting

router = APIRouter(prefix="/workspaces/{workspace_id}/invitations", tags=["Team invitations"],
                   dependencies=[Depends(workspace_rate_limit)])
public_router = APIRouter(prefix="/invitations", tags=["Team invitations"],
                          dependencies=[Depends(invitation_rate_limit)])

_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


# ── The team's side ────────────────────────────────────────────────────
async def _listing(db: AsyncSession, workspace_id: UUID, role) -> InvitationList:
    return InvitationList(
        email_enabled=settings.email_enabled,
        direct_add_allowed=await get_setting(db, "allow_direct_member_add"),
        expires_in_hours=await get_setting(db, "invitation_expiry_hours"),
        items=[InvitationRow(**row) for row in await invitations.listing(db, workspace_id, role)],
    )


@router.get("", response_model=InvitationList)
async def list_invitations(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, *APPROVER_ROLES)
    return await _listing(db, workspace_id, member.role)


@router.post("", response_model=MessageResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_invitation(workspace_id: UUID, req: InvitationCreate, request: Request,
                            db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Email someone a link to join. The answer is the same whether or not
    the address has a login."""
    member = await get_workspace_member(workspace_id, db, user)
    await invitations.invite(db, workspace_id=workspace_id, caller=user, caller_role=member.role,
                             email=req.email, role=req.role, ip=client_ip(request))
    await db.commit()
    mailer.kick()
    return MessageResponse(message=f"Invitation sent to {req.email}.")


@router.post("/{invitation_id}/resend", response_model=MessageResponse, status_code=status.HTTP_202_ACCEPTED)
async def resend_invitation(workspace_id: UUID, invitation_id: UUID, request: Request,
                            db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    invitation = await invitations.resend(db, workspace_id=workspace_id, invitation_id=invitation_id, caller=user,
                                          caller_role=member.role, ip=client_ip(request))
    email = invitation.email
    await db.commit()
    mailer.kick()
    return MessageResponse(message=f"A new invitation was sent to {email}. The old link no longer works.")


@router.delete("/{invitation_id}", response_model=MessageResponse)
async def cancel_invitation(workspace_id: UUID, invitation_id: UUID, request: Request,
                            db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    await invitations.cancel(db, workspace_id=workspace_id, invitation_id=invitation_id, caller=user,
                             caller_role=member.role, ip=client_ip(request))
    await db.commit()
    return MessageResponse(message="Invitation cancelled. Its link no longer works.")


# ── The invited person's side ──────────────────────────────────────────
def _problem(exc: LinkProblem) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content={"detail": exc.detail, "code": exc.code},
                        headers=_HEADERS)


async def _refused(exc: LinkProblem, request: Request, db: AsyncSession) -> JSONResponse:
    await db.rollback()
    if exc.code == "not_valid":
        await record_invalid_token(client_ip(request))
    return _problem(exc)


def _private(response: Response) -> None:
    for key, value in _HEADERS.items():
        response.headers[key] = value


SIGN_IN = LinkProblem("sign_in", 409, "This email already has a login. Sign in to join the team.")


@public_router.post("/view", response_model=InvitationView)
async def view_invitation(req: InvitationToken, request: Request, response: Response,
                          db: AsyncSession = Depends(get_db)):
    """What the page shows. Changes nothing: mail scanners open links too."""
    try:
        data = await invitations.view(db, req.token)
    except LinkProblem as exc:
        return await _refused(exc, request, db)
    _private(response)
    return InvitationView(**data)


@public_router.post("/join", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def join_as_new_person(req: InvitationJoin, request: Request, response: Response,
                             db: AsyncSession = Depends(get_db)):
    """A person without a login: choose a name and password, and join. No
    workspace of their own is created. The emailed link proved the address."""
    await public_decide_rate_limit(db, req.token)
    try:
        invitation, workspace = await invitations.open_for_joining(db, req.token)
        if await db.scalar(select(User.id).where(User.email == invitation.email)) is not None:
            raise SIGN_IN
        user = User(email=invitation.email, full_name=req.full_name, is_active=True,
                    password_hash=await hash_password_async(req.password),
                    # Same consent as signing up (0013): the form's "I agree" box.
                    terms_accepted_at=datetime.now(timezone.utc), terms_version=settings.TERMS_VERSION)
        db.add(user)
        try:
            await db.flush()
        except IntegrityError:    # they signed up at this very moment
            raise SIGN_IN from None
        record_audit_event(
            db, action=AuditAction.CREATE, entity_type="User", entity_id=user.id, workspace_id=None,
            user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"after": {"email": user.email, "via": "team invitation"}}, ip_address=client_ip(request))
        await invitations.complete(db, invitation, workspace, user, ip=client_ip(request))
    except LinkProblem as exc:
        return await _refused(exc, request, db)
    result = await start_session(db, request, response, user)
    _private(response)
    return result


@public_router.post("/accept", response_model=InvitationJoined)
async def accept_as_existing_login(req: InvitationToken, request: Request, response: Response,
                                   db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """An existing login needs both: the emailed link, and being signed in as
    that address. Neither is enough alone."""
    await public_decide_rate_limit(db, req.token)
    try:
        invitation, workspace = await invitations.open_for_joining(db, req.token)
        if user.email != invitation.email:
            raise LinkProblem("wrong_account", 403,
                              "This invitation is for a different email. Sign out, then sign in as that person.")
        await invitations.complete(db, invitation, workspace, user, ip=client_ip(request))
        joined = InvitationJoined(workspace_id=workspace.id, workspace_name=workspace.name)
    except LinkProblem as exc:
        mine = await invitations.joined_already(db, req.token, user) if exc.code == "already_joined" else None
        if mine is None:
            return await _refused(exc, request, db)
        joined = InvitationJoined(workspace_id=mine.id, workspace_name=mine.name)
    await db.commit()
    _private(response)
    return joined


@public_router.post("/decline", response_model=MessageResponse)
async def decline_invitation(req: InvitationDecline, request: Request, response: Response,
                             db: AsyncSession = Depends(get_db)):
    await public_decide_rate_limit(db, req.token)
    try:
        await invitations.decline(db, req.token, stop=req.stop, ip=client_ip(request))
    except LinkProblem as exc:
        return await _refused(exc, request, db)
    await db.commit()
    _private(response)
    return MessageResponse(message="You won't get more invitations at this address." if req.stop
                           else "You declined the invitation.")
