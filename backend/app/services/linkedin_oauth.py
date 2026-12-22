"""LinkedIn sign-in for a person's own profile.

Uses LinkedIn's two self-serve products: "Sign In with LinkedIn using OpenID
Connect" (who is this?) and "Share on LinkedIn" (post as them). Company pages
need the separately approved Community Management API and are not offered.
Tokens last about 60 days; only approved partners get refresh tokens, so the
person signs in again when theirs runs out.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from app.config import settings
from app.services.oauth_types import MissingPermission, SignedIn

POST_SCOPE = "w_member_social"
SCOPES = f"openid profile {POST_SCOPE}"


def configured() -> bool:
    return bool(settings.LINKEDIN_CLIENT_ID and settings.LINKEDIN_CLIENT_SECRET)


def authorization_url(state: str) -> str:
    return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode({
        "response_type": "code",
        "client_id": settings.LINKEDIN_CLIENT_ID,
        "redirect_uri": settings.LINKEDIN_REDIRECT_URI,
        "state": state,
        "scope": SCOPES,
    })


async def complete(code: str, state: str) -> SignedIn:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post("https://www.linkedin.com/oauth/v2/accessToken", data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": settings.LINKEDIN_CLIENT_ID,
            "client_secret": settings.LINKEDIN_CLIENT_SECRET,
            "redirect_uri": settings.LINKEDIN_REDIRECT_URI,
        })
        resp.raise_for_status()
        token = resp.json()
        granted = token.get("scope")
        if granted and POST_SCOPE not in granted.replace(",", " ").split():
            raise MissingPermission
        me = await client.get("https://api.linkedin.com/v2/userinfo",
                              headers={"Authorization": f"Bearer {token['access_token']}"})
        me.raise_for_status()
    person = me.json()   # `sub` is the person id used to post
    return SignedIn(
        account_id=person["sub"], name=person.get("name") or "LinkedIn profile", account_type="profile",
        access_token=token["access_token"],
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=int(token.get("expires_in") or 60 * 24 * 3600)),
        metadata={"author_urn": f"urn:li:person:{person['sub']}"})
