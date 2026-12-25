"""Social account connections.

Real OAuth (Facebook; LinkedIn and X the same way): POST /connect returns the authorization URL as JSON
(a browser navigation can't carry a Bearer header, and an XHR can't follow
a cross-origin redirect to facebook.com — the SPA does window.location).
The callback is PUBLIC (Facebook calls it) and authenticates via the
one-time `state` parameter.

Mock connect exists for development only — in production the endpoint
does not exist (fake "Published" results would destroy customer trust).
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.dependencies import client_ip, get_current_user, get_workspace_member, require_role
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import (
    AuditAction, SocialAccount, SocialPlatform, User, Workspace, WorkspaceMember,
    WorkspaceRole, WorkspaceStatus,
)
from app.schemas.schemas import ConnectStartResponse, MessageResponse, SocialAccountResponse
from app.services.audit import record_audit_event
from app.services.encryption import encrypt_token
from app.services.features import (
    PLATFORM_FEATURE, assert_enabled, enforce_limit, require_feature, resolve_features,
)
from app.services import linkedin_oauth, meta_oauth, x_oauth
from app.services.oauth_types import MissingPermission, describe_error

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/social", tags=["Social Accounts"], dependencies=[Depends(workspace_rate_limit)])

# One Facebook login connects Facebook pages and their Instagram accounts.
_META_FEATURES = ("facebook_publishing", "instagram_publishing")


_CALLBACK_PATH = "/api/v1/social/callback"


def _browser_cookie(provider: str) -> str:
    return f"connect_{provider}"


async def _start(response: Response, workspace_id: UUID, user: User, provider: str) -> str:
    state, browser = await meta_oauth.create_oauth_state(str(workspace_id), str(user.id), provider)
    # Lax, not Strict: the browser comes back from the platform's site.
    response.set_cookie(_browser_cookie(provider), browser, max_age=600, path=_CALLBACK_PATH, httponly=True,
                        secure=settings.COOKIE_SECURE, samesite="lax")
    return state


async def _still_may_connect(db: AsyncSession, workspace_id: UUID, user_id: UUID) -> bool:
    """They may have been removed, or made a member, while on the platform's site."""
    return await db.scalar(
        select(WorkspaceMember.id).join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id,
               WorkspaceMember.role.in_((WorkspaceRole.OWNER, WorkspaceRole.ADMIN)), User.is_active.is_(True))) is not None


async def _active_accounts(db: AsyncSession, workspace_id: UUID) -> int:
    return await db.scalar(
        select(func.count(SocialAccount.id)).where(
            SocialAccount.workspace_id == workspace_id, SocialAccount.is_active == True)  # noqa: E712
    )


@router.get("/workspaces/{workspace_id}/accounts", response_model=List[SocialAccountResponse])
async def list_accounts(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    await get_workspace_member(workspace_id, db, user)
    result = await db.execute(
        select(SocialAccount)
        .where(SocialAccount.workspace_id == workspace_id,
               SocialAccount.is_active == True)  # noqa: E712
        .order_by(SocialAccount.connected_at.desc())
    )
    return [SocialAccountResponse.model_validate(a) for a in result.scalars().all()]


class _AccountSaver:
    """Saves the accounts a finished sign-in brought back, within the plan.

    The plan is checked here, not trusted from /connect: it can change while
    the user is on the platform's site. `room` is how many more accounts fit
    (None = unlimited); the workspace row is locked so two callbacks at once
    cannot both fill the last place."""

    def __init__(self, db: AsyncSession, workspace_id: UUID, plan: dict, room: Optional[int],
                 expires_at: Optional[datetime]):
        self.db, self.workspace_id, self.plan = db, workspace_id, plan
        self.room, self.expires_at = room, expires_at
        self.skipped = 0

    @classmethod
    async def open(cls, db: AsyncSession, workspace_id: UUID, features: tuple, expires_at: Optional[datetime]):
        plan = await resolve_features(db, workspace_id, features + ("max_social_accounts",))
        account_limit = plan["max_social_accounts"]
        room: Optional[int] = None
        if not account_limit.enabled:
            room = 0
        elif account_limit.limit is not None:
            await db.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
            room = max(account_limit.limit - await _active_accounts(db, workspace_id), 0)
        return cls(db, workspace_id, plan, room, expires_at)

    async def save(self, platform: SocialPlatform, account_id: str, name: str, account_type: str,
                   token: str, metadata: dict, refresh_token: Optional[str] = None) -> bool:
        """Connect or refresh one account. False = left out by the plan."""
        if not self.plan[PLATFORM_FEATURE[platform]].enabled:
            self.skipped += 1
            return False
        existing = await self.db.scalar(
            select(SocialAccount).where(
                SocialAccount.workspace_id == self.workspace_id,
                SocialAccount.platform == platform,
                SocialAccount.platform_account_id == account_id,
            )
        )
        if not (existing and existing.is_active) and self.room is not None:  # takes a new place
            if self.room == 0:
                self.skipped += 1
                return False
            self.room -= 1
        refresh_encrypted = encrypt_token(refresh_token) if refresh_token else None
        if existing:  # reconnect: refresh the token in place
            existing.refresh_token_encrypted = refresh_encrypted
            existing.access_token_encrypted = encrypt_token(token)
            existing.token_expires_at = self.expires_at
            existing.platform_metadata = metadata
            existing.account_name = name
            existing.is_active = True
            existing.needs_reauth = False
        else:
            self.db.add(SocialAccount(
                workspace_id=self.workspace_id, platform=platform, platform_account_id=account_id,
                account_name=name, account_type=account_type,
                access_token_encrypted=encrypt_token(token), refresh_token_encrypted=refresh_encrypted,
                token_expires_at=self.expires_at,
                platform_metadata=metadata, is_active=True,
            ))
        return True


@router.post("/workspaces/{workspace_id}/connect/facebook", response_model=ConnectStartResponse)
async def start_facebook_connect(workspace_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
                                 user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)

    meta = await resolve_features(db, workspace_id, _META_FEATURES)
    if not any(v.enabled for v in meta.values()):
        assert_enabled(meta["facebook_publishing"])

    if not settings.META_APP_ID or not settings.META_APP_SECRET:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Facebook integration is not configured on this server.")

    # Cryptographic one-time state — CSRF protection on the OAuth flow.
    state = await _start(response, workspace_id, user, "facebook")
    return ConnectStartResponse(authorization_url=meta_oauth.facebook_authorization_url(state))


@router.get("/callback/facebook")
async def facebook_callback(
    request: Request,
    state: str = Query(...),
    code: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """PUBLIC endpoint — Facebook redirects the browser here.
    Authentication = the one-time state parameter."""
    consumed = await meta_oauth.consume_oauth_state(state, request.cookies.get(_browser_cookie("facebook")))
    if consumed is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Invalid or expired OAuth state.")
    workspace_id, user_id = consumed

    frontend = f"{settings.FRONTEND_URL}/social-accounts"
    suspended = await db.scalar(select(Workspace.status).where(Workspace.id == UUID(workspace_id)))
    if suspended == WorkspaceStatus.SUSPENDED:  # a GET, so the write guard does not see it
        return RedirectResponse(url=f"{frontend}?connected=0&reason=workspace_suspended")
    if error or not code or not await _still_may_connect(db, UUID(workspace_id), UUID(user_id)):
        return RedirectResponse(url=f"{frontend}?connected=0&reason=denied")

    try:
        token_data = await meta_oauth.exchange_code_for_token(code)
        user_token = token_data["access_token"]
        expires_in = int(token_data.get("expires_in") or 60 * 24 * 3600)
        fb_user_id = await meta_oauth.fetch_user_id(user_token)
        pages = await meta_oauth.fetch_user_pages(user_token)
    except Exception as exc:  # noqa: BLE001
        # Never log the exception text or traceback: httpx puts the full
        # request URL in it, and the token exchange URL carries the app
        # secret (client_secret) and the one-time code as query parameters.
        logger.error("Facebook OAuth exchange failed: %s", meta_oauth.describe_error(exc))
        return RedirectResponse(url=f"{frontend}?connected=0&reason=exchange_failed")

    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    saver = await _AccountSaver.open(db, UUID(workspace_id), _META_FEATURES, expires_at)

    connected = 0
    for page in pages:
        page_token = page.get("access_token")
        if not page_token:
            continue
        base_meta = {"page_id": page["id"], "fb_user_id": fb_user_id}
        ig = page.get("instagram_business_account") or {}

        connected += await saver.save(
            SocialPlatform.FACEBOOK, page["id"], page.get("name", "Facebook Page"), "page",
            page_token, {**base_meta, "ig_user_id": ig.get("id")} if ig else base_meta)

        # The IG business account publishes with the PAGE token, so it gets
        # its own row (own platform, own adapter) sharing that token.
        if ig.get("id"):
            connected += await saver.save(
                SocialPlatform.INSTAGRAM, ig["id"],
                f"@{ig['username']}" if ig.get("username") else f"{page.get('name', 'Page')} (Instagram)",
                "business", page_token, {**base_meta, "ig_user_id": ig["id"]})

    record_audit_event(
        db, action=AuditAction.CONNECT, entity_type="SocialAccount",
        entity_id=UUID(workspace_id), workspace_id=UUID(workspace_id),
        user_id=UUID(user_id), user_email="(oauth-callback)", user_name="(oauth-callback)",
        changes={"after": {"pages_connected": connected, "skipped_by_plan": saver.skipped}},
    )
    await db.commit()
    if saver.skipped:  # some accounts were left out: not in the plan, or over its limit
        return RedirectResponse(url=f"{frontend}?connected={connected}&skipped={saver.skipped}&reason=plan_limit")
    return RedirectResponse(url=f"{frontend}?connected={connected}")


# ── LinkedIn and X (one login = one profile) ──────────────────────────
_PROFILE_SIGN_IN = {SocialPlatform.LINKEDIN: linkedin_oauth, SocialPlatform.X: x_oauth}


async def _start_profile_connect(platform: SocialPlatform, workspace_id: UUID, response: Response, db: AsyncSession,
                                 user: User) -> ConnectStartResponse:
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    await require_feature(db, workspace_id, PLATFORM_FEATURE[platform])
    if not _PROFILE_SIGN_IN[platform].configured():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="This integration is not configured on this server.")
    state = await _start(response, workspace_id, user, platform.value)
    return ConnectStartResponse(authorization_url=_PROFILE_SIGN_IN[platform].authorization_url(state))


async def _finish_profile_connect(platform: SocialPlatform, request: Request, state: str, code: Optional[str],
                                  error: Optional[str], db: AsyncSession) -> RedirectResponse:
    """Authentication = the one-time state parameter."""
    consumed = await meta_oauth.consume_oauth_state(state, request.cookies.get(_browser_cookie(platform.value)), platform.value)
    if consumed is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Invalid or expired OAuth state.")
    workspace_id, user_id = UUID(consumed[0]), UUID(consumed[1])

    def back(connected: int, reason: Optional[str] = None) -> RedirectResponse:
        extra = f"&reason={reason}" if reason else ""
        return RedirectResponse(
            url=f"{settings.FRONTEND_URL}/social-accounts?platform={platform.value}&connected={connected}{extra}")

    if await db.scalar(select(Workspace.status).where(Workspace.id == workspace_id)) == WorkspaceStatus.SUSPENDED:
        return back(0, "workspace_suspended")
    if error and error != "access_denied" and not error.startswith("user_cancelled"):
        # e.g. unauthorized_scope_error: a product is missing from the platform app
        logger.error("%s refused the sign-in request: %r", platform.value, error[:80])
        return back(0, "app_setup")
    if error or not code or not await _still_may_connect(db, workspace_id, user_id):
        return back(0, "denied")

    try:
        found = await _PROFILE_SIGN_IN[platform].complete(code, state)
    except MissingPermission:
        return back(0, "app_setup")
    except Exception as exc:  # noqa: BLE001 — never log the exception itself (secrets)
        logger.error("%s OAuth exchange failed: %s", platform.value, describe_error(exc))
        return back(0, "exchange_failed")

    saver = await _AccountSaver.open(db, workspace_id, (PLATFORM_FEATURE[platform],), found.expires_at)
    connected = int(await saver.save(platform, found.account_id, found.name, found.account_type,
                                     found.access_token, found.metadata, found.refresh_token))
    record_audit_event(
        db, action=AuditAction.CONNECT, entity_type="SocialAccount", entity_id=workspace_id,
        workspace_id=workspace_id, user_id=user_id,
        user_email="(oauth-callback)", user_name="(oauth-callback)",
        changes={"after": {"platform": platform.value, "connected": connected, "skipped_by_plan": saver.skipped}},
    )
    await db.commit()
    return back(connected, "plan_limit" if saver.skipped else None)


@router.post("/workspaces/{workspace_id}/connect/linkedin", response_model=ConnectStartResponse)
async def start_linkedin_connect(workspace_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
                                 user: User = Depends(get_current_user)):
    return await _start_profile_connect(SocialPlatform.LINKEDIN, workspace_id, response, db, user)


@router.get("/callback/linkedin")
async def linkedin_callback(request: Request, state: str = Query(...), code: Optional[str] = Query(None),
                            error: Optional[str] = Query(None), db: AsyncSession = Depends(get_db)):
    """PUBLIC endpoint — LinkedIn redirects the browser here."""
    return await _finish_profile_connect(SocialPlatform.LINKEDIN, request, state, code, error, db)


@router.post("/workspaces/{workspace_id}/connect/x", response_model=ConnectStartResponse)
async def start_x_connect(workspace_id: UUID, response: Response, db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)):
    return await _start_profile_connect(SocialPlatform.X, workspace_id, response, db, user)


@router.get("/callback/x")
async def x_callback(request: Request, state: str = Query(...), code: Optional[str] = Query(None),
                     error: Optional[str] = Query(None), db: AsyncSession = Depends(get_db)):
    """PUBLIC endpoint — X redirects the browser here."""
    return await _finish_profile_connect(SocialPlatform.X, request, state, code, error, db)


# ── Development-only mock connect ─────────────────────────────────────
class MockConnectRequest(BaseModel):
    platform: SocialPlatform
    account_name: str
    platform_account_id: str
    account_type: Optional[str] = "page"


@router.post("/workspaces/{workspace_id}/connect/mock", response_model=SocialAccountResponse,
             status_code=status.HTTP_201_CREATED)
async def mock_connect(workspace_id: UUID, req: MockConnectRequest, request: Request,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    """DEVELOPMENT/STAGING ONLY — enables end-to-end testing without Meta
    credentials. Hidden in production."""
    if settings.is_production:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")

    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    await require_feature(db, workspace_id, PLATFORM_FEATURE[req.platform])

    existing = await db.scalar(
        select(SocialAccount).where(
            SocialAccount.workspace_id == workspace_id,
            SocialAccount.platform == req.platform,
            SocialAccount.platform_account_id == req.platform_account_id,
        )
    )
    if existing and existing.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="This account is already connected to the workspace.")
    await enforce_limit(db, workspace_id, "max_social_accounts",
                        lambda: _active_accounts(db, workspace_id))
    if existing:  # previously disconnected: reactivate in place (unique constraint)
        existing.is_active = True
        existing.needs_reauth = False
        existing.account_name = req.account_name
        existing.access_token_encrypted = encrypt_token(f"mock-{req.platform.value}-{req.platform_account_id}")
        existing.token_expires_at = datetime.now(timezone.utc) + timedelta(days=60)
        record_audit_event(
            db, action=AuditAction.CONNECT, entity_type="SocialAccount", entity_id=existing.id,
            workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"after": {"mock": True, "reconnected": True}}, ip_address=client_ip(request),
        )
        await db.commit()
        await db.refresh(existing)
        return SocialAccountResponse.model_validate(existing)

    account = SocialAccount(
        workspace_id=workspace_id,
        platform=req.platform,
        platform_account_id=req.platform_account_id,
        account_name=req.account_name,
        account_type=req.account_type,
        access_token_encrypted=encrypt_token(f"mock-{req.platform.value}-{req.platform_account_id}"),
        token_expires_at=datetime.now(timezone.utc) + timedelta(days=60),
        platform_metadata={"page_id": req.platform_account_id, "ig_user_id": req.platform_account_id},
        is_active=True,
    )
    db.add(account)
    record_audit_event(
        db, action=AuditAction.CONNECT, entity_type="SocialAccount", entity_id=workspace_id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"mock": True, "platform": req.platform.value}},
        ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(account)
    return SocialAccountResponse.model_validate(account)


@router.delete("/accounts/{account_id}", response_model=MessageResponse)
async def disconnect_account(account_id: UUID, request: Request,
                             db: AsyncSession = Depends(get_db),
                             user: User = Depends(get_current_user)):
    account = await db.scalar(select(SocialAccount).where(SocialAccount.id == account_id))
    if not account:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")

    member = await get_workspace_member(account.workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)

    account.is_active = False
    # The keys go too: connecting again brings new ones, and nobody should be
    # able to use a page its owner believes is disconnected.
    account.access_token_encrypted, account.refresh_token_encrypted = encrypt_token(""), None
    record_audit_event(
        db, action=AuditAction.DISCONNECT, entity_type="SocialAccount", entity_id=account.id,
        workspace_id=account.workspace_id, user_id=user.id, user_email=user.email,
        user_name=user.full_name, ip_address=client_ip(request),
    )
    await db.commit()
    return MessageResponse(message=f"Disconnected {account.account_name}.")
