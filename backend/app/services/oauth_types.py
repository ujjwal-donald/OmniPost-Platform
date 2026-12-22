"""What every platform's sign-in gives back to the connect callback."""
from dataclasses import dataclass, field
from datetime import datetime

import httpx


class MissingPermission(Exception):
    """Signed in, but the platform app did not grant what posting needs."""


@dataclass
class SignedIn:
    account_id: str
    name: str
    account_type: str
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None   # when the person must sign in again; None = we renew it
    metadata: dict = field(default_factory=dict)


def describe_error(exc: Exception) -> str:
    """Log-safe: the platform's status and error code, never tokens or secrets."""
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            body = exc.response.json()
            code = str(body.get("error") or body.get("code") or body.get("title"))[:80]
        except Exception:  # noqa: BLE001 — non-JSON body
            code = None
        return f"HTTP {exc.response.status_code} error={code}"
    return type(exc).__name__
