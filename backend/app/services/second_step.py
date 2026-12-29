"""The second step of staff sign-in: a 6-digit code from a phone app (TOTP,
RFC 6238), or one of ten backup codes.

- The key is encrypted at rest; backup codes are kept only as keyed hashes.
- A code works once: its time slot must be later than the last one used.
- Guessing is limited per login. Unlike the other limits this one fails
  closed: six digits are only safe when they can't be tried without end.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from fastapi import HTTPException, status

from app.config import settings
from app.models import StaffSecondStep
from app.services.encryption import decrypt_token, encrypt_token

PERIOD = 30                      # seconds; what every authenticator app assumes
BACKUP_CODES = 10
MAX_TRIES, TRIES_WINDOW = 10, 900
WRONG_CODE = "That code isn't right, or it was already used. Wait for the next one and try again."
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # nothing that looks like something else


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, counter: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_counter(secret: str, code: str, after: int, now: float | None = None) -> int | None:
    """The time slot this code belongs to: now, or one slot either side for a
    phone whose clock is a little off. Never a slot already used."""
    current = int((time.time() if now is None else now) // PERIOD)
    found = None
    for counter in (current - 1, current, current + 1):
        if hmac.compare_digest(code_at(secret, counter).encode(), code.encode()) and counter > after:
            found = counter
    return found


def otpauth_url(secret: str, email: str) -> str:
    """What the QR code holds."""
    issuer = f"{settings.PRODUCT_NAME} staff"
    return f"otpauth://totp/{quote(issuer)}:{quote(email)}?" + urlencode({"secret": secret, "issuer": issuer}, quote_via=quote)


def _plain(code: str) -> str:
    return "".join(c for c in code.lower() if c.isascii() and c.isalnum())


def hash_backup_code(code: str) -> str:
    """Keyed, so a copy of the database alone is not enough to guess them."""
    return hmac.new(settings.SECRET_KEY.encode(), b"backup-code:" + _plain(code).encode(), hashlib.sha256).hexdigest()


def new_backup_codes(step: StaffSecondStep) -> list[str]:
    """Ten new ones; the old ones stop working. Shown once."""
    codes = ["".join(secrets.choice(_ALPHABET) for _ in range(10)) for _ in range(BACKUP_CODES)]
    step.backup_code_hashes = [hash_backup_code(c) for c in codes]
    return [f"{c[:5]}-{c[5:]}" for c in codes]


async def limit_tries(user_id) -> None:
    from app.core.rate_limit import _hit

    try:
        allowed, retry_after = await _hit(f"second-step:{user_id}", MAX_TRIES, TRIES_WINDOW)
    except Exception:  # noqa: BLE001
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Codes can't be checked right now. Try again in a minute.") from None
    if not allowed:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many tries. Wait 15 minutes and try again.",
                            headers={"Retry-After": str(retry_after)})


async def clear_tries(user_id) -> None:
    """A right code: only wrong ones should add up."""
    from app.core.rate_limit import get_redis

    try:
        await get_redis().delete(f"rl:second-step:{user_id}")
    except Exception:  # noqa: BLE001 — it runs out by itself
        pass


async def check_code(step: StaffSecondStep, code: str) -> str | None:
    """Use up a code: "app", "backup", or None when it's wrong. The caller holds
    the person's row lock and commits, so one code can't be used twice at once."""
    await limit_tries(step.user_id)
    plain = _plain(code)
    if len(plain) == 6 and plain.isdigit():
        counter = matching_counter(decrypt_token(step.secret_encrypted), plain, step.last_counter)
        if counter is None:
            return None
        step.last_counter = counter
        await clear_tries(step.user_id)
        return "app"
    hashed = hash_backup_code(plain)
    if hashed not in step.backup_code_hashes:
        return None
    step.backup_code_hashes = [h for h in step.backup_code_hashes if h != hashed]
    await clear_tries(step.user_id)
    return "backup"


def start_setup(step: StaffSecondStep) -> str:
    """A key waiting for its first code. A phone already set up keeps working until then."""
    secret = new_secret()
    step.pending_secret_encrypted = encrypt_token(secret)
    return secret
