"""Outgoing email: queueing, wording and delivery.

Plan: docs/approval_reminders_certificate_plan.md §10.

How it works
- Code that wants to send an email calls `queue(...)`, which only adds an
  `email_outbox` row to the caller's own transaction: the email exists if
  and only if the thing it is about was committed.
- The Beat job `send_queued_emails` (workers/tasks/email.py) delivers
  queued rows through the configured backend, retries a few times, and wipes
  the body afterwards.
- Who gets email: users who left "email me about approvals" on, in a
  workspace whose plan includes `email_notifications`; client contacts only
  when the workspace switched client reminders on and the client has not
  opted out. In-app notifications never depend on any of this.

Backends (settings.EMAIL_BACKEND): console (log, development), smtp, off,
memory (tests read `SENT`).
"""
import hashlib
import hmac
import html
import logging
import threading
import re
import smtplib
import ssl
import unicodedata
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from uuid import UUID

from sqlalchemy import select

from app.config import settings
from app.models import BrandContact, EmailOutbox, EmailStatus, User
from app.services.encryption import decrypt_token, encrypt_token

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
SENT: list["Outgoing"] = []   # the "memory" backend (tests)


# ── Words people typed ─────────────────────────────────────────────────
# Names, brands and post titles come from customers, and anyone can sign up.
# In an email from us they must never become a link (a fake site in our name)
# or break the message. Mail apps turn web addresses into links by
# themselves, also in the plain-text part, so leaving out <a> is not enough.
REMOVED = "[link removed]"
NAME_MAX = 80
TITLE_MAX = 120
HEADLINE_MAX = 300
SUBJECT_MAX = 150
_ZWSP = "\u200b"
_JOINERS = "\u200c\u200d"        # needed to write Indian languages and some emoji
# A scheme ("http://", also with full-width : and /), www. or an email address.
# A handle ("@auracoffee") stays: nothing comes before its @.
_ADDRESS = re.compile(r"[/\\\uff0f]{2}|[:\uff1a][/\\\uff0f]|[\w.+-][@\uff20]|\bwww[.\uff0e\u3002\uff61]", re.IGNORECASE)
# A dot between two characters of one word: a domain such as "evil.com". Not
# the dot in a number or price ("2.5%", "Rs.500/-"): after it come only digits,
# then the end of the word or a sign. "99.co" and "go.4.in" are domains.
_INNER_DOT = re.compile(r"(?<=[^\s.])([.\uff0e\u3002\uff61])(?=[^\s.])(?![0-9]+(?:[^\w.]|$))")


def clean(value: str | None, *, limit: int = NAME_MAX, subject: bool = False) -> str:
    """Typed text made safe for an email: one line, no hidden or control
    characters, no web or email addresses. A name that looks like a website
    ("Booking.com") still reads the same: an invisible space after the dot
    stops mail apps from linking it (not in subjects, which are never linked)."""
    kept = []
    for ch in value or "":
        category = unicodedata.category(ch)
        if ch.isspace() or category in ("Zl", "Zp") or (category == "Cc"):
            kept.append(" ")
        elif category in ("Cf", "Cs", "Co", "Cn") and ch not in _JOINERS and not _is_tag(ch):
            continue
        else:
            kept.append(ch)
    words = [REMOVED if _ADDRESS.search(w) else w for w in "".join(kept).split()]
    text = " ".join(words)
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    if subject:
        return text
    return _INNER_DOT.sub(r"\1" + _ZWSP, text)


def _is_tag(ch: str) -> bool:
    """Flag-emoji tag characters (England, Scotland, Wales)."""
    return 0xE0020 <= ord(ch) <= 0xE007F


@dataclass(frozen=True)
class Recipient:
    email: str
    name: str | None = None

    @property
    def first_name(self) -> str:
        first = clean(self.name).split(" ")[0]
        return first if first and not first.startswith("[") else "there"


@dataclass(frozen=True)
class Outgoing:
    to_email: str
    to_name: str | None
    subject: str
    text: str
    reply_to: str | None = None
    kind: str = ""


# ── Recipients ─────────────────────────────────────────────────────────
def _wants_email():
    return (User.is_active.is_(True), User.email_notifications.is_(True))


async def user_recipients(db, user_ids, *, exclude: UUID | None = None) -> list[Recipient]:
    ids = {u for u in user_ids if u is not None and u != exclude}
    if not ids:
        return []
    rows = (await db.execute(select(User.email, User.full_name).where(User.id.in_(ids), *_wants_email()))).all()
    return [Recipient(email, name) for email, name in rows]


def user_recipients_sync(db, user_ids, *, exclude: UUID | None = None) -> list[Recipient]:
    ids = {u for u in user_ids if u is not None and u != exclude}
    if not ids:
        return []
    rows = db.execute(select(User.email, User.full_name).where(User.id.in_(ids), *_wants_email())).all()
    return [Recipient(email, name) for email, name in rows]


def contact_can_be_emailed(contact: BrandContact | None) -> bool:
    return bool(contact and contact.email and contact.is_active and contact.forgotten_at is None
                and contact.email_opt_out_at is None)


# ── Queueing ───────────────────────────────────────────────────────────
def queue(db, *, kind: str, to: Recipient, subject: str, text: str, workspace_id: UUID | None = None,
          post_id: UUID | None = None, reply_to: str | None = None) -> EmailOutbox | None:
    """Add one email to the caller's transaction (sync or async session:
    it only calls add). Nothing is queued when this server has email off."""
    if not settings.email_enabled:
        return None
    row = EmailOutbox(
        workspace_id=workspace_id, post_id=post_id, kind=kind, to_email=to.email.strip().lower(),
        to_name=_header(to.name, 120) or None, reply_to=reply_to, subject=subject[:255],
        body_encrypted=encrypt_token(text), status=EmailStatus.QUEUED, attempts=0,
    )
    db.add(row)
    return row


_kicking = threading.Lock()


def kick() -> None:
    """Ask the worker to send now instead of at the next Beat tick. Best
    effort: Beat delivers within a minute anyway."""
    if not _kicking.acquire(blocking=False):     # one is on its way already; it takes every waiting email
        return

    def send() -> None:
        try:
            from app.workers.tasks.email import send_queued_emails

            send_queued_emails.apply_async(retry=False, expires=60)
        except Exception:  # noqa: BLE001 — broker down: Beat is the safety net
            logger.warning("could not dispatch send_queued_emails; Beat will send")
        finally:
            _kicking.release()

    # In its own thread: with the broker down this call waits for seconds, and
    # in the request itself that froze every other visitor too.
    threading.Thread(target=send, daemon=True).start()


# ── Wording ────────────────────────────────────────────────────────────
def post_url(post_id) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/posts/{post_id}"


def _signature(workspace_name: str | None) -> str:
    where = f" in {clean(workspace_name)}" if workspace_name else ""
    return (f"You get these emails because you approve posts{where} on {settings.PRODUCT_NAME}. "
            f"Turn them off in Settings: {settings.FRONTEND_URL.rstrip('/')}/settings")


def approval_email(*, to: Recipient, headline: str, post_id, workspace_name: str | None) -> tuple[str, str]:
    """Subject and body for a manager: the bell message plus a link."""
    text = (f"Hi {to.first_name},\n\n{clean(headline, limit=HEADLINE_MAX)}\n\n"
            f"Open the post: {post_url(post_id)}\n\n{_signature(workspace_name)}")
    return clean(headline, limit=SUBJECT_MAX, subject=True), text


def client_reminder_email(*, to: Recipient, agency: str, brand: str, post_title: str, when: str,
                          overdue: bool, sent_by: str | None, sent_on: str | None, stop_url: str) -> tuple[str, str]:
    """A reminder to a client. The link itself is not repeated: only its
    fingerprint is stored, so we point to the message that carried it."""
    subject = f"Reminder: a post for {clean(brand, subject=True)} is waiting for your approval"
    agency, brand, sent_by = clean(agency), clean(brand), clean(sent_by)
    post_title = clean(post_title, limit=TITLE_MAX)
    deadline = f"It was needed by {when}." if overdue else f"It's needed by {when}."
    link = (f"Please use the approval link {sent_by or agency} sent you{f' on {sent_on}' if sent_on else ''}."
            " If you can't find it, reply to this email and they'll send it again.")
    text = (f"Hi {to.first_name},\n\n{agency} is waiting for your answer on the post \"{post_title}\" "
            f"for {brand}. {deadline}\n\n{link}\n\n"
            f"This reminder was sent by {settings.PRODUCT_NAME} for {agency}. "
            f"To stop these reminders, open: {stop_url}")
    return subject, text


def password_reset_email(*, to: Recipient, link: str, hours: int) -> tuple[str, str]:
    subject = f"Reset your {settings.PRODUCT_NAME} password"
    text = (f"Hi {to.first_name},\n\nSomeone asked to reset the password for this email address on "
            f"{settings.PRODUCT_NAME}. To choose a new password, open this link:\n\n{link}\n\n"
            f"It works once, for {hours} hours. If you didn't ask for this, ignore this email: "
            "your password stays as it is.")
    return subject, text


def password_changed_email(*, to: Recipient) -> tuple[str, str]:
    """Tells the owner of the address, in case it wasn't them. No link: a
    "click here" in a security warning is what phishing looks like."""
    subject = f"Your {settings.PRODUCT_NAME} password was changed"
    text = (f"Hi {to.first_name},\n\nThe password for your {settings.PRODUCT_NAME} login was just changed, and every "
            "other device was signed out.\n\nIf this was you, there is nothing to do. If it wasn't, open the sign-in "
            "page, choose \"Forgot password?\" to set a new one, and tell your workspace owner.")
    return subject, text


def second_step_email(*, to: Recipient, what: str) -> tuple[str, str]:
    """Platform staff: something changed about their second step. No link, as above."""
    subject = f"Your {settings.PRODUCT_NAME} staff sign-in"
    text = (f"Hi {to.first_name},\n\n{what} your {settings.PRODUCT_NAME} staff login.\n\nIf this was you, there is "
            "nothing to do. If it wasn't, change your password now and tell another super admin at once.")
    return subject, text


def team_invitation_email(*, to: Recipient, inviter: str, team: str, role: str, link: str,
                          hours: int) -> tuple[str, str]:
    """Goes to people who may never have heard of us: say who is asking, and
    that doing nothing is fine."""
    who = {"admin": "a manager: you can write, check and approve posts",
           "member": "a member: you can write posts and send them for approval"}[role]
    lasts = f"{hours // 24} days" if hours % 24 == 0 and hours > 24 else f"{hours} hours"
    subject = f"{clean(inviter, limit=60, subject=True)} invited you to {clean(team, limit=60, subject=True)}"
    text = (f"Hi {to.first_name},\n\n{clean(inviter)} invited you to join {clean(team)} on "
            f"{settings.PRODUCT_NAME} as {who}.\n\nSee the invitation: {link}\n\n"
            f"The link works once, for {lasts}, and is only for you: please don't forward it. "
            "If you don't know this team, ignore this email and nothing happens. "
            "You can also decline, or stop all invitations, on that page.")
    return subject, text


# ── Client opt-out links ───────────────────────────────────────────────
def _opt_out_signature(contact_id: UUID) -> str:
    digest = hmac.new(settings.SECRET_KEY.encode(), f"contact-email-opt-out:{contact_id}".encode(),
                      hashlib.sha256).hexdigest()
    return digest[:40]


def opt_out_token(contact_id: UUID) -> str:
    """Signed, never stored: it proves the holder received an email we sent
    to this contact. It can only switch that contact's reminders off."""
    return f"{contact_id}.{_opt_out_signature(contact_id)}"


def opt_out_url(contact_id: UUID) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/email/stop#{opt_out_token(contact_id)}"


def read_opt_out_token(token: str) -> UUID | None:
    try:
        raw_id, signature = (token or "").split(".", 1)
        contact_id = UUID(raw_id)
    except (ValueError, AttributeError):
        return None
    return contact_id if hmac.compare_digest(signature.encode("utf-8", "replace"),
                                              _opt_out_signature(contact_id).encode()) else None


# ── Delivery ───────────────────────────────────────────────────────────
def _is_our_url(word: str) -> bool:
    """Only addresses of this app become links. The "/" matters: without it
    "https://our.app.evil.com" and "https://our.app@evil.com" would pass."""
    return word.startswith(settings.FRONTEND_URL.rstrip("/") + "/") and not set(word) & set("\"'<>\\")


def _as_html(text: str) -> str:
    """The same words as simple HTML: paragraphs, and our own links to tap."""
    paragraphs = []
    for block in text.split("\n\n"):
        lines = []
        for line in block.split("\n"):
            lines.append(" ".join(
                f'<a href="{html.escape(w)}">{html.escape(w)}</a>' if _is_our_url(w) else html.escape(w)
                for w in line.split(" ")))
        paragraphs.append(f"<p style=\"margin:0 0 14px\">{'<br>'.join(lines)}</p>")
    return ("<div style=\"font-family:system-ui,-apple-system,Segoe UI,sans-serif;font-size:15px;"
            f"line-height:1.5;color:#1a2030;max-width:560px\">{''.join(paragraphs)}</div>")


def _header(value: str | None, limit: int = 255) -> str:
    """One line, whatever was stored: a line break would make the email
    impossible to send. Applied when sending too, for rows queued earlier."""
    return clean(value, limit=limit, subject=True)


def build_message(out: Outgoing) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((settings.PRODUCT_NAME, settings.EMAIL_FROM_ADDRESS or "no-reply@localhost"))
    message["To"] = formataddr((_header(out.to_name, 120), out.to_email))
    message["Subject"] = _header(out.subject)
    if out.reply_to:
        message["Reply-To"] = out.reply_to
    message["Auto-Submitted"] = "auto-generated"   # so vacation responders stay quiet
    text = out.text.encode("utf-8", "replace").decode("utf-8")   # half a character can't be sent
    message.set_content(text)
    message.add_alternative(_as_html(text), subtype="html")
    return message


def deliver(out: Outgoing) -> None:
    """Send one email through the configured backend. Raises on failure."""
    backend = settings.EMAIL_BACKEND
    if backend == "memory":
        SENT.append(out)
    elif backend == "console":
        logger.info("[Email] to=%s subject=%s\n%s", out.to_email, out.subject, out.text)
    elif backend == "smtp":
        message = build_message(out)
        context = ssl.create_default_context()
        if settings.SMTP_SSL:
            client = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, context=context,
                                      timeout=settings.SMTP_TIMEOUT_SECONDS)
        else:
            client = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=settings.SMTP_TIMEOUT_SECONDS)
        with client:
            if settings.SMTP_STARTTLS and not settings.SMTP_SSL:
                client.starttls(context=context)
            if settings.SMTP_USERNAME:
                client.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            client.send_message(message)
    else:  # "off": the row should never have been queued
        raise RuntimeError("Email is switched off on this server.")


def outgoing_from_row(row: EmailOutbox) -> Outgoing:
    return Outgoing(to_email=row.to_email, to_name=row.to_name, subject=row.subject,
                    text=decrypt_token(row.body_encrypted), reply_to=row.reply_to, kind=row.kind)
