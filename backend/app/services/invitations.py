"""Team invitations: creating, sending, accepting and declining.

Security model
- The emailed link IS the proof that the address belongs to the person, so its
  secret goes to that inbox only: no API returns it, the owner cannot copy it
  (whoever holds it could create that person's login and, for example, approve
  their own posts as somebody else). 32 random bytes, only the SHA-256 stored,
  after `#` in the URL so it cannot land in server logs.
- An existing login needs BOTH the link and being signed in as that address.
- Opening a link changes nothing (mail scanners open links); joining does.
- Inviting answers the same whether or not the address has an account.
- The inviter's rights are checked again when the person joins.

Locking: every change locks the workspace row first, then the invitation, so
join, resend, cancel and the member limit are always handled one at a time.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, text

from app.config import settings
from app.core.dependencies import APPROVER_ROLES, assert_workspace_writable
from app.models import (
    AuditAction, EmailOutbox, EmailStatus, InvitationOptOut, NotificationType, User, Workspace,
    WorkspaceInvitation, WorkspaceMember, WorkspaceRole,
)
from app.services import accounts
from app.services import email as mailer
from app.services.approval_links import LinkProblem
from app.services.audit import record_audit_event
from app.services.features import enforce_limit
from app.services.platform_settings import get_setting

EMAIL_KIND = "team_invitation"
DAY = timedelta(days=1)
DECLINED_SHOWN_FOR = timedelta(days=14)

NOT_VALID = "This invitation doesn't work any more. Ask the team for a new one."
ASK_AGAIN = "The person who invited you can't add people to this team any more. Ask the team for a new invitation."
EMAIL_OFF = "Email isn't set up on this server yet, so invitations can't be sent."


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def link_url(raw_token: str) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/join#{raw_token}"


def email_key(email: str) -> str:
    """Keyed, so the opt-out table cannot be turned back into addresses."""
    return hmac.new(settings.SECRET_KEY.encode(), f"invitation-opt-out:{email.lower()}".encode(),
                    hashlib.sha256).hexdigest()


def _not_valid() -> LinkProblem:
    return LinkProblem("not_valid", 404, NOT_VALID)


# ── Queries ────────────────────────────────────────────────────────────
def is_open():
    return and_(WorkspaceInvitation.accepted_at.is_(None), WorkspaceInvitation.declined_at.is_(None),
                WorkspaceInvitation.cancelled_at.is_(None))


def _already_member():
    """The address belongs to a member already (added another way meanwhile)."""
    return (select(WorkspaceMember.id).join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == WorkspaceInvitation.workspace_id,
                   User.email == WorkspaceInvitation.email)
            .correlate(WorkspaceInvitation).exists())


async def _lock_workspace(db, workspace_id: UUID) -> Workspace | None:
    return await db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())


async def _role_in(db, workspace_id: UUID, user_id: UUID | None) -> WorkspaceRole | None:
    """The role of an ACTIVE member, or None. The row stays as it is until we commit."""
    if user_id is None:
        return None
    return await db.scalar(
        select(WorkspaceMember.role).join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id,
               User.is_active.is_(True))
        .with_for_update(read=True, of=WorkspaceMember))


def may_invite(role: WorkspaceRole | None, invited_as: WorkspaceRole) -> bool:
    """The owner invites anyone; a manager invites members only."""
    return role == WorkspaceRole.OWNER or (role == WorkspaceRole.ADMIN and invited_as == WorkspaceRole.MEMBER)


async def open_seats_used(db, workspace_id: UUID, *, except_email: str) -> int:
    """Members plus invitations that can still be accepted."""
    members = await db.scalar(select(func.count(WorkspaceMember.id))
                              .where(WorkspaceMember.workspace_id == workspace_id))
    waiting = await db.scalar(select(func.count(WorkspaceInvitation.id)).where(
        WorkspaceInvitation.workspace_id == workspace_id, is_open(), WorkspaceInvitation.expires_at > utcnow(),
        WorkspaceInvitation.email != except_email, ~_already_member()))
    return int(members or 0) + int(waiting or 0)


# ── Inviting ───────────────────────────────────────────────────────────
def _too_many(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=detail)


async def _check_sending_limits(db, workspace: Workspace, email: str) -> None:
    # One at a time per address, so two workspaces can't both pass the check.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 12))"), {"key": f"invite:{email}"})
    since = utcnow() - DAY
    recent = select(func.count(EmailOutbox.id)).where(EmailOutbox.kind == EMAIL_KIND, EmailOutbox.created_at >= since)
    per_workspace = await get_setting(db, "max_invitations_per_workspace_per_day")
    if (await db.scalar(recent.where(EmailOutbox.workspace_id == workspace.id)) or 0) >= per_workspace:
        raise _too_many(f"Your team can send {per_workspace} invitations a day. Try again tomorrow.")
    per_address = await get_setting(db, "max_invitations_per_address_per_day")
    if (await db.scalar(recent.where(EmailOutbox.to_email == email)) or 0) >= per_address:
        raise _too_many("This address has been sent enough invitations for today. Try again tomorrow.")
    # The worker would silently drop it: refuse here instead, so the owner knows.
    daily_cap = await get_setting(db, "max_emails_per_workspace_per_day")
    used = await db.scalar(select(func.count(EmailOutbox.id)).where(
        EmailOutbox.workspace_id == workspace.id,
        or_(EmailOutbox.status == EmailStatus.QUEUED,
            and_(EmailOutbox.status == EmailStatus.SENT, EmailOutbox.sent_at >= since))))
    if (used or 0) >= daily_cap:
        raise _too_many("Your team has reached its daily email limit. Try again tomorrow.")


async def _send(db, invitation: WorkspaceInvitation, *, workspace: Workspace, inviter: User) -> None:
    """Give the invitation a new link and queue its email."""
    hours = await get_setting(db, "invitation_expiry_hours")
    raw, now = new_token(), utcnow()
    invitation.token_hash = hash_token(raw)
    invitation.expires_at = now + timedelta(hours=hours)
    invitation.last_sent_at = now
    invitation.invited_by_user_id = inviter.id
    invitation.email_outbox_id = None
    # No outbox row = the list shows "couldn't be sent". Never says why.
    if await db.get(InvitationOptOut, email_key(invitation.email)) is None:
        to = mailer.Recipient(invitation.email)
        subject, body = mailer.team_invitation_email(
            to=to, inviter=inviter.full_name, team=workspace.name, role=invitation.role.value,
            link=link_url(raw), hours=hours)
        # No reply-to: the inviter's own address was never checked.
        row = mailer.queue(db, kind=EMAIL_KIND, to=to, subject=subject, text=body, workspace_id=workspace.id)
        await db.flush()
        invitation.email_outbox_id = row.id if row is not None else None


def _audit(db, action: AuditAction, invitation: WorkspaceInvitation, *, user: User | None, ip: str | None,
           name: str = "", **after) -> None:
    record_audit_event(
        db, action=action, entity_type="WorkspaceInvitation", entity_id=invitation.id,
        workspace_id=invitation.workspace_id, user_id=user.id if user else None,
        user_email=user.email if user else invitation.email, user_name=user.full_name if user else name,
        changes={"after": {"email": invitation.email, "role": invitation.role.value, **after}}, ip_address=ip)


def require_email() -> None:
    if not settings.email_enabled:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=EMAIL_OFF)


def _require_may_invite(role: WorkspaceRole | None, invited_as: WorkspaceRole) -> None:
    if invited_as == WorkspaceRole.OWNER:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The owner role cannot be assigned here.")
    if role not in APPROVER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient workspace permissions")
    if not may_invite(role, invited_as):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the workspace owner can invite a manager.")


async def invite(db, *, workspace_id: UUID, caller: User, caller_role: WorkspaceRole, email: str,
                 role: WorkspaceRole, ip: str | None) -> WorkspaceInvitation:
    _require_may_invite(caller_role, role)
    require_email()
    workspace = await _lock_workspace(db, workspace_id)
    member = await db.scalar(
        select(WorkspaceMember.id).join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, User.email == email))
    if member is not None:    # no secret: the caller sees the member list
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This person is already in your team.")
    await enforce_limit(db, workspace_id, "max_members",
                        lambda: open_seats_used(db, workspace_id, except_email=email),
                        message=None)
    await _check_sending_limits(db, workspace, email)

    invitation = await db.scalar(
        select(WorkspaceInvitation).where(WorkspaceInvitation.workspace_id == workspace_id,
                                          WorkspaceInvitation.email == email, is_open())
        .with_for_update().execution_options(populate_existing=True))
    if invitation is None:
        invitation = WorkspaceInvitation(workspace_id=workspace_id, email=email, role=role, send_count=1)
        await _send(db, invitation, workspace=workspace, inviter=caller)
        db.add(invitation)
        await db.flush()
    else:
        # Inviting again replaces it. A manager can't quietly turn the
        # owner's manager invitation into a member one.
        _require_may_invite(caller_role, invitation.role)
        invitation.role = role
        invitation.send_count += 1
        await _send(db, invitation, workspace=workspace, inviter=caller)
    _audit(db, AuditAction.INVITE, invitation, user=caller, ip=ip, sent=invitation.send_count)
    return invitation


async def _manageable(db, *, workspace_id: UUID, invitation_id: UUID, caller_role: WorkspaceRole,
                      statuses=None) -> tuple[Workspace, WorkspaceInvitation]:
    """Lock the workspace and the invitation; refuse what the caller may not manage."""
    workspace = await _lock_workspace(db, workspace_id)
    invitation = await db.scalar(
        select(WorkspaceInvitation).where(WorkspaceInvitation.id == invitation_id,
                                          WorkspaceInvitation.workspace_id == workspace_id)
        .with_for_update().execution_options(populate_existing=True))
    if caller_role not in APPROVER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient workspace permissions")
    if invitation is None or not may_invite(caller_role, invitation.role):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
    if invitation.accepted_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This person has already joined.")
    if invitation.cancelled_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
    return workspace, invitation


async def resend(db, *, workspace_id: UUID, invitation_id: UUID, caller: User, caller_role: WorkspaceRole,
                 ip: str | None) -> WorkspaceInvitation:
    require_email()
    _, invitation = await _manageable(db, workspace_id=workspace_id, invitation_id=invitation_id,
                                      caller_role=caller_role)
    if invitation.declined_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This person declined. Invite them again if that was a mistake.")
    return await invite(db, workspace_id=workspace_id, caller=caller, caller_role=caller_role,
                        email=invitation.email, role=invitation.role, ip=ip)


async def cancel(db, *, workspace_id: UUID, invitation_id: UUID, caller: User, caller_role: WorkspaceRole,
                 ip: str | None) -> None:
    _, invitation = await _manageable(db, workspace_id=workspace_id, invitation_id=invitation_id,
                                      caller_role=caller_role)
    invitation.cancelled_at = utcnow()
    _audit(db, AuditAction.INVITE_CANCEL, invitation, user=caller, ip=ip)


async def listing(db, workspace_id: UUID, caller_role: WorkspaceRole) -> list[dict]:
    """Open invitations, and recently declined ones unless invited again."""
    newer = (select(WorkspaceInvitation.id.label("id"), func.row_number().over(
        partition_by=WorkspaceInvitation.email, order_by=WorkspaceInvitation.created_at.desc()).label("n"))
        .where(WorkspaceInvitation.workspace_id == workspace_id,
               WorkspaceInvitation.accepted_at.is_(None), WorkspaceInvitation.cancelled_at.is_(None),
               or_(WorkspaceInvitation.declined_at.is_(None),
                   WorkspaceInvitation.declined_at > utcnow() - DECLINED_SHOWN_FOR),
               ~_already_member()).subquery())
    stmt = (select(WorkspaceInvitation, User.full_name, EmailOutbox.status)
            .join(newer, and_(newer.c.id == WorkspaceInvitation.id, newer.c.n == 1))
            .outerjoin(User, User.id == WorkspaceInvitation.invited_by_user_id)
            .outerjoin(EmailOutbox, EmailOutbox.id == WorkspaceInvitation.email_outbox_id)
            .order_by(WorkspaceInvitation.created_at.desc()))
    if caller_role != WorkspaceRole.OWNER:
        stmt = stmt.where(WorkspaceInvitation.role == WorkspaceRole.MEMBER)
    now = utcnow()
    delivery = {EmailStatus.QUEUED: "sending", EmailStatus.SENT: "sent"}
    return [dict(
        id=inv.id, email=inv.email, role=inv.role.value, invited_by=name,
        status="declined" if inv.declined_at else "waiting" if inv.expires_at > now else "expired",
        delivery=delivery.get(sent, "failed"), expires_at=inv.expires_at, last_sent_at=inv.last_sent_at,
        can_manage=may_invite(caller_role, inv.role),
    ) for inv, name, sent in (await db.execute(stmt)).all()]


# ── The invited person ─────────────────────────────────────────────────
async def _find(db, raw_token: str, *, lock: bool) -> tuple[WorkspaceInvitation, Workspace]:
    stmt = select(WorkspaceInvitation).where(WorkspaceInvitation.token_hash == hash_token(raw_token))
    invitation = await db.scalar(stmt)
    if invitation is None:
        raise _not_valid()
    if not lock:
        return invitation, await db.get(Workspace, invitation.workspace_id)
    workspace = await _lock_workspace(db, invitation.workspace_id)
    # Read again under the lock: it may have been cancelled, re-sent or used.
    invitation = await db.scalar(stmt.with_for_update().execution_options(populate_existing=True))
    if invitation is None:
        raise _not_valid()
    return invitation, workspace


def _check_open(invitation: WorkspaceInvitation) -> None:
    if invitation.accepted_at is not None:
        raise LinkProblem("already_joined", 409, "You've already joined this team. Sign in to open it.")
    if invitation.declined_at is not None or invitation.cancelled_at is not None \
            or invitation.expires_at <= utcnow():
        raise _not_valid()


async def view(db, raw_token: str) -> dict:
    invitation, workspace = await _find(db, raw_token, lock=False)
    _check_open(invitation)
    inviter = await db.get(User, invitation.invited_by_user_id) if invitation.invited_by_user_id else None
    has_login = await db.scalar(select(User.id).where(User.email == invitation.email)) is not None
    return dict(workspace_name=workspace.name, role=invitation.role.value,
                invited_by=inviter.full_name if inviter else None, email=invitation.email,
                account="existing" if has_login else "new", expires_at=invitation.expires_at)


async def open_for_joining(db, raw_token: str) -> tuple[WorkspaceInvitation, Workspace]:
    """Everything that must hold at the moment of joining, under lock."""
    invitation, workspace = await _find(db, raw_token, lock=True)
    _check_open(invitation)
    await assert_workspace_writable(db, workspace.id)
    inviter_role = await _role_in(db, workspace.id, invitation.invited_by_user_id)
    if not may_invite(inviter_role, invitation.role):
        raise LinkProblem("ask_again", 409, ASK_AGAIN)
    return invitation, workspace


async def joined_already(db, raw_token: str, user: User) -> Workspace | None:
    """The team this person joined with this very link, if they are still in
    it. Their first "Join" arrived but the answer got lost: pressing it again
    must finish normally. Nobody else, and nobody since removed, gets this."""
    invitation = await db.scalar(
        select(WorkspaceInvitation).where(WorkspaceInvitation.token_hash == hash_token(raw_token)))
    if invitation is None or invitation.accepted_by_user_id != user.id:
        return None
    if await _role_in(db, invitation.workspace_id, user.id) is None:
        return None
    return await db.get(Workspace, invitation.workspace_id)


async def complete(db, invitation: WorkspaceInvitation, workspace: Workspace, user: User, *, ip: str | None) -> None:
    """Make `user` a member. The caller has checked who they are."""
    now = utcnow()
    if user.platform_role is not None or not user.is_active:
        raise _not_valid()
    exists = await db.scalar(select(WorkspaceMember.id).where(
        WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.user_id == user.id))
    # First, so that becoming a member doesn't void this very invitation.
    invitation.accepted_at, invitation.accepted_by_user_id = now, user.id
    await db.flush()
    review_switched_on = False
    if exists is None:
        review_switched_on = await accounts.add_member(
            db, workspace_id=workspace.id, user_id=user.id, role=invitation.role,
            enable_review_on_second_member=True)
    user.email_verified_at = user.email_verified_at or now
    _audit(db, AuditAction.INVITE_ACCEPT, invitation, user=user, ip=ip)
    message = f"{user.full_name} accepted the invitation and joined the team."
    if review_switched_on:
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="Workspace", entity_id=workspace.id,
            workspace_id=workspace.id, user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"before": {"allow_self_approval": True}, "after": {"allow_self_approval": False},
                     "reason": "automatic: second member joined"}, ip_address=ip)
        message += " Posts now need approval from someone other than their author."
    _tell_the_team(db, invitation, workspace, NotificationType.INVITATION_ACCEPTED, message, user.full_name)


async def decline(db, raw_token: str, *, stop: bool, ip: str | None) -> None:
    """Saying no. "Stop" also works on a link that is no longer open."""
    invitation, workspace = await _find(db, raw_token, lock=True)
    if stop and await db.get(InvitationOptOut, email_key(invitation.email)) is None:
        db.add(InvitationOptOut(email_hash=email_key(invitation.email)))
    if invitation.accepted_at is None and invitation.declined_at is None and invitation.cancelled_at is None:
        invitation.declined_at = utcnow()
        _audit(db, AuditAction.INVITE_DECLINE, invitation, user=None, ip=ip, name="Invited person (email link)")
        _tell_the_team(db, invitation, workspace, NotificationType.INVITATION_DECLINED,
                       f"{invitation.email} declined the invitation to your team.", None)
    elif not stop:
        raise _not_valid()


def _tell_the_team(db, invitation: WorkspaceInvitation, workspace: Workspace, type: NotificationType,
                   message: str, actor: str | None) -> None:
    from app.services.approvals import notify

    notify(db, workspace_id=workspace.id, user_ids=[workspace.owner_id, invitation.invited_by_user_id],
           type=type, message=message, actor_name=(actor or "")[:120] or None)
