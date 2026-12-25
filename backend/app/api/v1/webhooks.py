"""Meta compliance webhooks — REQUIRED for Meta App Review.

Both endpoints are public (Meta calls them) and authenticate via Meta's
signed_request: base64url payload + HMAC-SHA256 signature over the app
secret, verified constant-time.
"""
import base64
import hashlib
import hmac
import json
import logging
import uuid

from fastapi import APIRouter, Form, HTTPException, status
from sqlalchemy import case, delete, or_, select, update

from app.config import settings
from app.db.session import get_async_session_factory
from app.models import (
    AuditAction, EmailOutbox, Notification, NotificationType, Post, PostMetricSnapshot, PublishJob, SocialAccount, SocialPlatform,
)
from app.services.audit import record_audit_event
from app.services.encryption import encrypt_token

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


def _parse_signed_request(signed_request: str) -> dict:
    # An empty secret would make HMAC("") trivially forgeable — refuse to
    # process anything rather than let anyone disconnect customer accounts.
    if not settings.META_APP_SECRET:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Meta integration is not configured on this server.")
    try:
        encoded_sig, payload = signed_request.split(".", 1)
        sig = base64.urlsafe_b64decode(encoded_sig + "=" * (-len(encoded_sig) % 4))
        expected = hmac.new(settings.META_APP_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("bad signature")
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return data
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Invalid signed_request") from None


def _accounts_of(platform_user_id: str):
    """Every Page and Instagram account connected through this person's Facebook login."""
    return select(SocialAccount).where(
        SocialAccount.platform.in_([SocialPlatform.FACEBOOK, SocialPlatform.INSTAGRAM]),
        or_(SocialAccount.platform_account_id == platform_user_id,
            SocialAccount.platform_metadata["fb_user_id"].astext == platform_user_id))


def _record(db, account: SocialAccount, action: AuditAction, reason: str) -> None:
    record_audit_event(
        db, action=action, entity_type="SocialAccount",
        entity_id=account.id, workspace_id=account.workspace_id,
        user_id=None, user_email="(meta-webhook)", user_name="(meta-webhook)",
        changes={"after": {"reason": reason}},
    )


async def _deactivate_user_accounts(platform_user_id: str, reason: str) -> int:
    if not platform_user_id:
        return 0
    async with get_async_session_factory()() as db:
        accounts = (await db.scalars(_accounts_of(platform_user_id).where(SocialAccount.is_active.is_(True)))).all()
        for account in accounts:
            account.is_active = False
            account.needs_reauth = True
            account.access_token_encrypted, account.refresh_token_encrypted = encrypt_token(""), None
            _record(db, account, AuditAction.DISCONNECT, reason)
        await db.commit()
    return len(accounts)


async def _erase_user_accounts(platform_user_id: str) -> int:
    """Meta was asked to delete this person's data: erase everything we got from
    Meta through their login, now, also for accounts disconnected long ago.

    The rows stay, emptied, because posts and approvals point at them; what the
    team wrote itself is theirs and is not touched. Connecting the same Page
    again makes a new row (the old one no longer has its id)."""
    if not platform_user_id:
        return 0
    async with get_async_session_factory()() as db:
        accounts = (await db.scalars(_accounts_of(platform_user_id).with_for_update())).all()
        ids = [a.id for a in accounts]
        if not ids:
            return 0
        jobs = select(PublishJob.id).where(PublishJob.social_account_id.in_(ids))
        posts = select(PublishJob.post_id).where(PublishJob.social_account_id.in_(ids))
        keep = {"synchronize_session": False}
        await db.execute(delete(PostMetricSnapshot).where(PostMetricSnapshot.publish_job_id.in_(jobs)).execution_options(**keep))
        # The page's name is in the text of these notices, and in the per-post summary.
        await db.execute(delete(Notification).where(
            Notification.type == NotificationType.PUBLISH_FAILED, Notification.post_id.in_(posts)).execution_options(**keep))
        await db.execute(delete(EmailOutbox).where(
            EmailOutbox.kind == "publish_failed", EmailOutbox.post_id.in_(posts)).execution_options(**keep))
        for account_id in ids:      # the summary is keyed by account: LinkedIn's part stays
            await db.execute(update(Post).where(Post.id.in_(posts), Post.publish_result.is_not(None)).values(
                publish_result=Post.publish_result.op("-")(str(account_id))).execution_options(**keep))
        # Ids and links of posts on Meta, half-finished uploads, Meta's error texts.
        await db.execute(update(PublishJob).where(PublishJob.social_account_id.in_(ids)).values(
            result=None, publish_progress=None,
            error_message=case((PublishJob.error_message.is_not(None), "The details were deleted at the account owner's request.")),
        ).execution_options(**keep))
        for account in accounts:
            account.is_active = False
            account.needs_reauth = True
            account.account_name = "Deleted account"
            account.account_type = None
            account.platform_account_id = f"erased-{account.id}"
            account.access_token_encrypted = encrypt_token("")
            account.refresh_token_encrypted = None
            account.token_expires_at = None
            account.platform_metadata = {}
            _record(db, account, AuditAction.DELETE, "Meta data deletion request: everything received from Meta was erased.")
        await db.commit()
    return len(ids)


@router.post("/meta/deauthorize")
async def meta_deauthorize(signed_request: str = Form(...)):
    """A page admin removed the app — disable the connection immediately."""
    data = _parse_signed_request(signed_request)
    user_id = str(data.get("user_id", ""))
    count = await _deactivate_user_accounts(user_id, "User deauthorized the app on Facebook.")
    logger.info(f"[Meta webhook] Deauthorize: {count} account(s) disabled")
    return {"status": "ok"}


@router.post("/meta/data-deletion")
async def meta_data_deletion(signed_request: str = Form(...)):
    """Meta data-deletion request: erased before we answer. Must return a status URL + code."""
    data = _parse_signed_request(signed_request)
    user_id = str(data.get("user_id", ""))
    count = await _erase_user_accounts(user_id)
    confirmation_code = uuid.uuid4().hex
    # The code, never the person's Facebook id: that is part of what was just deleted.
    logger.info(f"[Meta webhook] Data deletion done, code={confirmation_code}: {count} account(s) erased")
    return {
        "url": f"{settings.website_url}/data-deletion?code={confirmation_code}",
        "confirmation_code": confirmation_code,
    }
