"""The monthly brand report, built only from what we record ourselves:
what was published, how approvals went and how reliable publishing was, plus
(stage B-1, when the plan has it) the numbers the platforms gave us.

Plan: docs/post_types_reports_ai_plan.md §3.

A deleted post takes its publish jobs and approval history with it, so it
is no longer counted.
"""
from collections import Counter
from datetime import datetime, timezone
from statistics import median
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, true
from sqlalchemy.orm import selectinload

from app.models import (
    ApprovalAction, ApprovalLog, JobStatus, MediaType, Post, PublishJob, SocialAccount,
)
from app.services import metrics
from app.services.storage import display_key, get_storage


def month_window(month: str, zone: str) -> tuple[datetime, datetime]:
    """[start, end) of "YYYY-MM" as that zone's calendar sees it, in UTC."""
    year, number = int(month[:4]), int(month[5:7])
    tz = ZoneInfo(zone)
    start = datetime(year, number, 1, tzinfo=tz)
    end = datetime(year + number // 12, number % 12 + 1, 1, tzinfo=tz)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def previous_month(month: str) -> str:
    year, number = int(month[:4]), int(month[5:7])
    return f"{year - 1:04d}-12" if number == 1 else f"{year:04d}-{number - 1:02d}"


def _percent(part: int, whole: int) -> int | None:
    return round(100 * part / whole) if whole else None


async def _published(db, brand_id: UUID, start: datetime, end: datetime, with_numbers: bool) -> list[dict]:
    """One entry per post, in publishing order, with every channel it went to."""
    rows = (await db.execute(
        select(PublishJob, SocialAccount.platform, SocialAccount.account_name)
        .join(Post, Post.id == PublishJob.post_id)
        .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
        .where(Post.brand_id == brand_id, PublishJob.status == JobStatus.COMPLETED,
               PublishJob.processed_at >= start, PublishJob.processed_at < end)
        .order_by(PublishJob.processed_at, PublishJob.id)
    )).all()
    numbers = await metrics.latest(db, [job.id for job, *_ in rows]) if with_numbers else {}
    channels: dict[UUID, list[dict]] = {}
    for job, platform, account_name in rows:
        channels.setdefault(job.post_id, []).append({
            "platform": platform.value, "account_name": account_name,
            "url": (job.result or {}).get("url"), "published_at": job.processed_at,
            "numbers": numbers.get(job.id),
        })
    if not channels:
        return []
    posts = {p.id: p for p in (await db.scalars(
        select(Post).options(selectinload(Post.media)).where(Post.id.in_(channels))
    )).all()}
    storage = get_storage()
    entries = []
    for post_id, went_to in channels.items():
        post = posts[post_id]
        photo = next((m for m in post.media if m.media_type == MediaType.IMAGE), None)
        entries.append({
            "post_id": post.id, "title": post.title, "caption": post.caption,
            "image_url": storage.display_url(display_key(photo)) if photo else None,
            "published_at": went_to[0]["published_at"], "channels": went_to,
        })
    return entries


async def _approvals(db, brand_id: UUID, start: datetime, end: datetime) -> dict:
    """Decisions made in the month. Each is measured from the submission it
    answers, which may have been sent the month before."""
    answered = (
        select(ApprovalLog.id.label("id"), ApprovalLog.created_at.label("decided_at"),
               ApprovalLog.post_id.label("post_id"), ApprovalLog.action.label("action"),
               ApprovalLog.approval_link_id.label("link_id"))
        .join(Post, Post.id == ApprovalLog.post_id)
        .where(Post.brand_id == brand_id,
               ApprovalLog.action.in_([ApprovalAction.APPROVED, ApprovalAction.REJECTED]),
               ApprovalLog.created_at >= start, ApprovalLog.created_at < end)
        .subquery()
    )
    sent = (
        select(ApprovalLog.created_at.label("sent_at"), ApprovalLog.due_at.label("due_at"))
        .where(ApprovalLog.post_id == answered.c.post_id, ApprovalLog.action == ApprovalAction.SUBMITTED,
               ApprovalLog.created_at <= answered.c.decided_at)
        .order_by(ApprovalLog.created_at.desc()).limit(1)
        .lateral()
    )
    rows = (await db.execute(
        select(answered.c.action, answered.c.link_id, answered.c.decided_at, sent.c.sent_at, sent.c.due_at)
        .select_from(answered.outerjoin(sent, true()))
    )).all()

    approved = [r for r in rows if r.action == ApprovalAction.APPROVED]
    minutes = [(r.decided_at - r.sent_at).total_seconds() / 60 for r in approved if r.sent_at]
    with_deadline = [r for r in approved if r.due_at]
    on_time = sum(r.decided_at <= r.due_at for r in with_deadline)
    return {
        "approved": len(approved),
        "approved_by_client": sum(r.link_id is not None for r in approved),
        "changes_requested": len(rows) - len(approved),
        "median_approval_minutes": round(median(minutes), 1) if minutes else None,
        "with_deadline": len(with_deadline),
        "on_time": on_time,
        "on_time_percent": _percent(on_time, len(with_deadline)),
    }


async def _publishing(db, brand_id: UUID, start: datetime, end: datetime) -> dict:
    """How each send to a channel ended. A failed send that worked on a later
    try is the same job, so it counts once, as sent."""
    counts = dict((await db.execute(
        select(PublishJob.status, func.count(PublishJob.id))
        .join(Post, Post.id == PublishJob.post_id)
        .where(Post.brand_id == brand_id, PublishJob.processed_at >= start, PublishJob.processed_at < end,
               PublishJob.status.in_([JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.NEEDS_REVIEW]))
        .group_by(PublishJob.status)
    )).all())
    sent, failed = counts.get(JobStatus.COMPLETED, 0), counts.get(JobStatus.FAILED, 0)
    unknown = counts.get(JobStatus.NEEDS_REVIEW, 0)
    return {"sent": sent, "failed": failed, "needs_review": unknown,
            "success_percent": _percent(sent, sent + failed + unknown)}


async def monthly_report(db, brand_id: UUID, month: str, zone: str, *, with_numbers: bool = False) -> dict:
    start, end = month_window(month, zone)
    before = previous_month(month)
    posts = await _published(db, brand_id, start, end, with_numbers)
    per_channel = Counter(c["platform"] for p in posts for c in p["channels"])
    previous = await db.scalar(
        select(func.count(func.distinct(PublishJob.post_id)))
        .join(Post, Post.id == PublishJob.post_id)
        .where(Post.brand_id == brand_id, PublishJob.status == JobStatus.COMPLETED,
               PublishJob.processed_at >= month_window(before, zone)[0], PublishJob.processed_at < start)
    )
    now = datetime.now(timezone.utc)
    return {
        "month": month, "timezone": zone, "starts_at": start, "ends_at": end,
        "generated_at": now, "month_finished": end <= now,
        "posts_published": len(posts), "previous_posts_published": previous or 0,
        "channels": [{"platform": p, "posts": n} for p, n in sorted(per_channel.items())],
        "approvals": await _approvals(db, brand_id, start, end),
        "publishing": await _publishing(db, brand_id, start, end),
        "posts": posts,
        "performance": metrics.totals([c["numbers"] for p in posts for c in p["channels"]]) if with_numbers else None,
    }
