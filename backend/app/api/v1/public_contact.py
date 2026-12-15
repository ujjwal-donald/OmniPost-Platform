"""Public website contact form (no login).

The marketing website posts here from its Contact page: a question or an
early-access request. The message is stored in `contact_requests` and, when
the super admin has set `contact_inbox_email`, emailed to the team through
the normal email outbox.

Abuse controls: a per-IP hourly limit (platform setting
`contact_requests_per_hour_per_ip`), a hidden "website" field that people
leave empty and bots fill in, and strict length limits. The endpoint never
says whether an address is known and never returns stored data.
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import client_ip
from app.core.rate_limit import _hit
from app.db.session import get_db
from app.models import ContactRequest
from app.services import email as mailer
from app.services.platform_settings import get_setting

router = APIRouter(prefix="/public/contact", tags=["Public website"])

EMAIL_KIND = "contact_request"
_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
_KIND_LABEL = {"contact": "Question", "early_access": "Early access request"}


class ContactIn(BaseModel):
    kind: Literal["contact", "early_access"] = "contact"
    name: str = Field(..., max_length=120)
    email: EmailStr
    company: Optional[str] = Field(None, max_length=160)
    message: str = Field(..., max_length=4000)
    # Honeypot: hidden on the page. People leave it empty; many bots don't.
    website: str = Field("", max_length=200)

    @field_validator("name", "message")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("This field is required")
        return v

    @field_validator("company")
    @classmethod
    def blank_is_none(cls, v: Optional[str]) -> Optional[str]:
        v = (v or "").strip()
        return v or None


async def contact_rate_limit(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """Per IP, per hour. Fails open if Redis is down, like the other public
    limiters: availability of the form beats a hard dependency on Redis."""
    try:
        per_hour = await get_setting(db, "contact_requests_per_hour_per_ip")
        allowed, retry_after = await _hit(f"contact:ip:{client_ip(request)}", per_hour, 3600)
    except Exception:  # noqa: BLE001
        return
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many messages. Please try again later.",
                            headers={"Retry-After": str(retry_after)})


def _notification(row: ContactRequest) -> tuple[str, str]:
    """Subject and text of the email to the team. Typed words are cleaned:
    a sender must not be able to put a working link into our own email."""
    label = _KIND_LABEL[row.kind]
    name = mailer.clean(row.name)
    company = mailer.clean(row.company) if row.company else "—"
    subject = f"Website: {label} from {mailer.clean(row.name, subject=True)}"
    lines = [
        f"{label} from the website.",
        "",
        f"Name:     {name}",
        f"Email:    {row.email}",
        f"Company:  {company}",
        "",
        "Message:",
        *[mailer.clean(line, limit=500) for line in row.message.splitlines()],
        "",
        "Reply to this email to answer them.",
    ]
    return subject, "\n".join(lines)


@router.post("", status_code=202, dependencies=[Depends(contact_rate_limit)])
async def send_contact(req: ContactIn, request: Request, db: AsyncSession = Depends(get_db)):
    # A filled honeypot looks exactly like success, so the bot learns nothing.
    if req.website.strip():
        return JSONResponse({"ok": True}, status_code=202, headers=_HEADERS)

    row = ContactRequest(
        kind=req.kind, name=req.name, email=req.email.lower(), company=req.company,
        message=req.message, ip_address=client_ip(request)[:45],
    )
    db.add(row)

    inbox = (await get_setting(db, "contact_inbox_email") or "").strip()
    queued = None
    if inbox:
        subject, text = _notification(row)
        queued = mailer.queue(db, kind=EMAIL_KIND, to=mailer.Recipient(inbox, "Team"),
                              subject=subject, text=text, reply_to=row.email)
    await db.commit()
    if queued is not None:
        mailer.kick()
    return JSONResponse({"ok": True}, status_code=202, headers=_HEADERS)
