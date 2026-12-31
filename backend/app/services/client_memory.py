"""Client memory: what a brand's client asked for before.

A comment is a real "asked for changes" answer, from a client link or a
manager: a `rejected` row of approval_logs. The app's own notes in that
column ("Withdrawn by the author...") sit on other actions and never count.

Plan: docs/client_memory_plan.md.
"""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, or_, select

from app.models import ApprovalAction, ApprovalLink, ApprovalLog, ChangeRequestText, ClientRule, Post, User

FEATURE = "client_memory"
MAX_RULES = 30          # a longer list won't be read
RECENT = timedelta(days=365)
RECENT_SHOWN = 5


# ── The wording a comment was about ────────────────────────────────────
def _text(caption: str | None, hashtags: list | None, cta: str | None) -> str:
    tags = " ".join(f"#{str(h).lstrip('#')}" for h in hashtags or [])
    return "\n\n".join(part for part in ((caption or "").strip(), tags, (cta or "").strip()) if part)


def wording_of(post: Post) -> list[dict]:
    """The shared text, then each network that had its own."""
    shared = _text(post.caption, post.hashtags, post.cta)
    out = [{"platforms": [], "text": shared}]
    for platform, own in sorted((post.platform_targets or {}).items()):
        own = own or {}
        text = _text(own["caption"] if own.get("caption") is not None else post.caption,
                     own["hashtags"] if own.get("hashtags") is not None else post.hashtags,
                     own["cta"] if "cta" in own else post.cta)
        if text == shared:
            continue
        same = next((w for w in out[1:] if w["text"] == text), None)
        if same:
            same["platforms"].append(platform)
        else:
            out.append({"platforms": [platform], "text": text})
    return out


async def keep_wording(db, log: ApprovalLog, post: Post) -> None:
    """Call where changes are asked for, in the same transaction. Kept while
    the feature is off too, so comments make sense once it is switched on."""
    await db.flush()   # the row needs the log's id
    db.add(ChangeRequestText(approval_log_id=log.id, wording=wording_of(post)))


# ── Reading ────────────────────────────────────────────────────────────
def comments_query(brand_id: UUID, *columns):
    return (select(*columns).select_from(ApprovalLog)
            .join(Post, Post.id == ApprovalLog.post_id)
            .outerjoin(User, User.id == ApprovalLog.user_id)
            .outerjoin(ChangeRequestText, ChangeRequestText.approval_log_id == ApprovalLog.id)
            .where(Post.brand_id == brand_id, ApprovalLog.action == ApprovalAction.REJECTED,
                   ApprovalLog.rejection_reason.is_not(None), ChangeRequestText.hidden_at.is_(None)))


async def comments(db, brand_id: UUID, *, limit: int, offset: int = 0, search: str | None = None,
                   since: datetime | None = None) -> list[dict]:
    has_rule = (select(ClientRule.id).where(ClientRule.source_log_id == ApprovalLog.id,
                                            ClientRule.brand_id == brand_id).exists())
    stmt = _narrow(comments_query(brand_id, ApprovalLog, Post.title, User.full_name,
                                  ChangeRequestText.wording, has_rule), search, since)
    rows = await db.execute(stmt.order_by(ApprovalLog.created_at.desc(), ApprovalLog.id).limit(limit).offset(offset))
    return [{"log_id": log.id, "post_id": log.post_id, "post_title": title, "words": log.rejection_reason,
             "said_by": log.actor_name if log.approval_link_id else name,
             "from_client": log.approval_link_id is not None, "created_at": log.created_at,
             "wording": wording, "has_rule": ruled}
            for log, title, name, wording, ruled in rows.all()]


async def count_comments(db, brand_id: UUID, search: str | None = None) -> int:
    return await db.scalar(_narrow(comments_query(brand_id, func.count(ApprovalLog.id)), search, None)) or 0


def _narrow(stmt, search: str | None, since: datetime | None):
    if since is not None:
        stmt = stmt.where(ApprovalLog.created_at >= since)
    if search:
        stmt = stmt.where(or_(*(c.icontains(search, autoescape=True) for c in (
            ApprovalLog.rejection_reason, ApprovalLog.actor_name, User.full_name, Post.title))))
    return stmt


async def comment(db, brand_id: UUID, log_id: UUID):
    """(log, who said it) of one comment that is still in this brand's memory, or None."""
    row = (await db.execute(comments_query(brand_id, ApprovalLog, User.full_name)
                            .where(ApprovalLog.id == log_id))).one_or_none()
    return (row[0], row[0].actor_name if row[0].approval_link_id else row[1]) if row else None


async def recent_comments(db, brand_id: UUID) -> list[dict]:
    return await comments(db, brand_id, limit=RECENT_SHOWN, since=datetime.now(timezone.utc) - RECENT)


async def rules(db, brand_id: UUID) -> list[tuple[ClientRule, str | None]]:
    """Each rule with the name of the person who saved it, oldest first."""
    return (await db.execute(
        select(ClientRule, User.full_name).outerjoin(User, User.id == ClientRule.created_by)
        .where(ClientRule.brand_id == brand_id).order_by(ClientRule.created_at, ClientRule.id))).all()


async def mentions_of_contact(db, brand_id: UUID, contact_id: UUID, name: str) -> tuple[int, int]:
    """(rules, comments) that still name a contact whose details are being erased."""
    ruled = await db.scalar(select(func.count(ClientRule.id)).where(
        ClientRule.brand_id == brand_id, func.lower(ClientRule.asked_by_name) == name.lower())) or 0
    said = await db.scalar(comments_query(brand_id, func.count(ApprovalLog.id))
                           .join(ApprovalLink, ApprovalLink.id == ApprovalLog.approval_link_id)
                           .where(ApprovalLink.contact_id == contact_id)) or 0
    return ruled, said
