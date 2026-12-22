"""X (Twitter) sign-in, and keeping the login alive.

OAuth 2.0 with PKCE. An access token lasts two hours, so the publish worker
renews it with the refresh token just before posting. X may replace the refresh
token each time: the new pair is saved, under a lock on the account, at once.
"""
import base64
import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from sqlalchemy import select

from app.config import settings
from app.core.exceptions import PermanentPublishError, RetryablePublishError
from app.models import SocialAccount
from app.services.encryption import decrypt_token, encrypt_token
from app.services.oauth_types import MissingPermission, SignedIn

logger = logging.getLogger(__name__)

TOKEN_URL = "https://api.x.com/2/oauth2/token"
SCOPES = "tweet.read tweet.write users.read media offline.access"
RENEW_BEFORE = timedelta(minutes=10)


def configured() -> bool:
    return bool(settings.X_CLIENT_ID and settings.X_CLIENT_SECRET)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _verifier(state: str) -> str:
    """PKCE secret for one sign-in. Made from the one-time state and our app
    secret, so it needs no storage and the browser never sees it."""
    return _b64(hmac.new(settings.X_CLIENT_SECRET.encode(), f"pkce:{state}".encode(), hashlib.sha256).digest())


def authorization_url(state: str) -> str:
    return "https://x.com/i/oauth2/authorize?" + urlencode({
        "response_type": "code",
        "client_id": settings.X_CLIENT_ID,
        "redirect_uri": settings.X_REDIRECT_URI,
        "scope": SCOPES,
        "state": state,
        "code_challenge": _b64(hashlib.sha256(_verifier(state).encode()).digest()),
        "code_challenge_method": "S256",
    })


def _expiry(token: dict) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=int(token.get("expires_in") or 7200))).isoformat()


async def complete(code: str, state: str) -> SignedIn:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(TOKEN_URL, auth=(settings.X_CLIENT_ID, settings.X_CLIENT_SECRET), data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.X_REDIRECT_URI,
            "code_verifier": _verifier(state),
        })
        resp.raise_for_status()
        token = resp.json()
        granted = token.get("scope")
        if not token.get("refresh_token") or (granted and "tweet.write" not in granted.split()):
            raise MissingPermission
        me = await client.get("https://api.x.com/2/users/me",
                              headers={"Authorization": f"Bearer {token['access_token']}"})
        me.raise_for_status()
    user = me.json()["data"]
    return SignedIn(
        account_id=user["id"], name=f"@{user['username']}", account_type="profile",
        access_token=token["access_token"], refresh_token=token["refresh_token"],
        metadata={"username": user["username"], "access_expires_at": _expiry(token)})


def fresh_access_token(db, account: SocialAccount) -> str:
    """The account's access token, renewed first when it is about to run out.
    Two posts at once must not both use the same refresh token: row lock."""
    account = db.execute(
        select(SocialAccount).where(SocialAccount.id == account.id).with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    current = decrypt_token(account.access_token_encrypted)
    expires = (account.platform_metadata or {}).get("access_expires_at")
    if current.startswith("mock-") or (
            expires and datetime.fromisoformat(expires) - datetime.now(timezone.utc) > RENEW_BEFORE):
        db.commit()  # release the lock
        return current

    reconnect = "X login has expired. Reconnect the X account, then try again."
    if not account.refresh_token_encrypted:
        account.needs_reauth = True
        raise PermanentPublishError(reconnect)
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(TOKEN_URL, auth=(settings.X_CLIENT_ID, settings.X_CLIENT_SECRET), data={
                "grant_type": "refresh_token",
                "refresh_token": decrypt_token(account.refresh_token_encrypted),
            })
    except httpx.RequestError as exc:
        raise RetryablePublishError(f"X login renewal failed ({type(exc).__name__}); will retry.") from exc
    if resp.status_code == 429 or resp.status_code >= 500:
        raise RetryablePublishError(f"X login renewal failed (HTTP {resp.status_code}); will retry.")
    if resp.status_code != 200:
        logger.error("X login renewal refused for account %s: HTTP %s", account.id, resp.status_code)
        account.needs_reauth = True
        raise PermanentPublishError(reconnect)

    token = resp.json()
    account.access_token_encrypted = encrypt_token(token["access_token"])
    if token.get("refresh_token"):
        account.refresh_token_encrypted = encrypt_token(token["refresh_token"])
    account.platform_metadata = {**(account.platform_metadata or {}), "access_expires_at": _expiry(token)}
    db.commit()  # at once: X may already have cancelled the old pair
    return token["access_token"]
