"""The numbers of published posts, as the screens show them. Collected by
app/workers/tasks/metrics.py; read here. A number nobody gave us is None."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.config import settings
from app.models import Brand, JobStatus, Post, PostMetricSnapshot, PublishJob, SocialAccount
from app.services.insights import METRICS, SUPPORTED

FEATURE = "post_analytics"
SUMMED = ("views", "likes", "comments", "shares", "saves")
INTERACTIONS = ("likes", "comments", "shares", "saves")
TOP_POSTS = 5
# Read at one hour, by a job that runs every 15 minutes and may have to try again.
FIRST_NUMBERS_WITHIN = timedelta(hours=4)


async def workspace_of(db, post: Post) -> UUID:
    return await db.scalar(select(Brand.workspace_id).where(Brand.id == post.brand_id))


async def latest(db, job_ids: list[UUID]) -> dict[UUID, dict]:
    """The newest numbers of each publish job that has any."""
    if not job_ids:
        return {}
    s = PostMetricSnapshot
    rows = await db.scalars(
        select(s).where(s.publish_job_id.in_(job_ids), s.error.is_(None))
        .distinct(s.publish_job_id).order_by(s.publish_job_id, s.fetched_at.desc()))
    return {r.publish_job_id: {"fetched_at": r.fetched_at, **{m: getattr(r, m) for m in METRICS}} for r in rows}


def _sum(values) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def totals(numbers: list[dict | None]) -> dict:
    known = [n for n in numbers if n]
    return {"placements": len(numbers), "measured": len(known), **{m: _sum(n[m] for n in known) for m in SUMMED}}


def _denied(account: SocialAccount) -> bool:
    return bool((account.platform_metadata or {}).get("insights_denied")) or account.needs_reauth or not account.is_active


async def for_post(db, post_id: UUID) -> list[dict]:
    rows = (await db.execute(
        select(PublishJob, SocialAccount).join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
        .where(PublishJob.post_id == post_id, PublishJob.status == JobStatus.COMPLETED)
        .order_by(PublishJob.processed_at, PublishJob.id))).all()
    ids = [job.id for job, _ in rows]
    numbers = await latest(db, ids)
    errors = dict((await db.execute(
        select(PostMetricSnapshot.publish_job_id, PostMetricSnapshot.error)
        .where(PostMetricSnapshot.publish_job_id.in_(ids), PostMetricSnapshot.error.is_not(None))
        .order_by(PostMetricSnapshot.fetched_at))).all()) if ids else {}
    now = datetime.now(timezone.utc)

    def state(job: PublishJob, account: SocialAccount) -> str:
        if job.id in numbers:
            return "ok"
        if account.platform not in SUPPORTED:
            return "not_offered"
        if not (job.result or {}).get("platform_post_id"):
            return "unavailable"
        if _denied(account):
            return "reconnect"
        if job.id in errors:
            return "too_few" if errors[job.id] == "too_few" else "unavailable"
        if settings.is_production and not settings.META_INSIGHTS_ENABLED:
            return "unavailable"
        return "pending" if now - job.processed_at < FIRST_NUMBERS_WITHIN else "unavailable"

    return [{"job_id": job.id, "platform": account.platform.value, "account_name": account.account_name,
             "published_at": job.processed_at, "state": state(job, account), "numbers": numbers.get(job.id)}
            for job, account in rows]


async def analytics(db, workspace_id: UUID, *, days: int, brand_id: UUID | None, zone: str) -> dict:
    start = datetime.now(timezone.utc) - timedelta(days=days)
    stmt = (
        select(PublishJob, SocialAccount, Post.title, Post.caption, Brand.name.label("brand_name"))
        .join(Post, Post.id == PublishJob.post_id).join(Brand, Brand.id == Post.brand_id)
        .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
        .where(Brand.workspace_id == workspace_id, PublishJob.status == JobStatus.COMPLETED,
               PublishJob.processed_at >= start)
        .order_by(PublishJob.processed_at, PublishJob.id)
    )
    if brand_id is not None:
        stmt = stmt.where(Post.brand_id == brand_id)
    rows = (await db.execute(stmt)).all()
    numbers = await latest(db, [r.PublishJob.id for r in rows])

    per_channel: dict[str, list] = defaultdict(list)
    posts: dict[UUID, dict] = {}
    for r in rows:
        job, found = r.PublishJob, numbers.get(r.PublishJob.id)
        per_channel[r.SocialAccount.platform.value].append(found)
        post = posts.setdefault(job.post_id, {
            "post_id": job.post_id, "title": r.title, "caption": r.caption, "brand_name": r.brand_name,
            "published_at": job.processed_at, "platforms": [], "found": []})
        if r.SocialAccount.platform.value not in post["platforms"]:
            post["platforms"].append(r.SocialAccount.platform.value)
        if found:
            post["found"].append(found)

    seen = []
    by_weekday: dict[int, list[int]] = defaultdict(list)
    for post in posts.values():
        views = _sum(n["views"] for n in post["found"])
        if views is None:
            continue
        interactions = _sum(n[m] for n in post["found"] for m in INTERACTIONS) or 0
        seen.append({**{k: v for k, v in post.items() if k != "found"}, "views": views, "interactions": interactions})
        by_weekday[post["published_at"].astimezone(ZoneInfo(zone)).weekday()].append(views)

    return {
        "days": days, "starts_at": start, "posts": len(posts),
        "totals": totals([n for found in per_channel.values() for n in found]),
        "channels": [{"platform": p, **totals(found)} for p, found in sorted(per_channel.items())],
        "weekdays": [{"weekday": d, "posts": len(v), "average_views": round(sum(v) / len(v))}
                     for d, v in sorted(by_weekday.items())],
        "top_posts": sorted(seen, key=lambda p: (-p["views"], -p["interactions"]))[:TOP_POSTS],
        "reconnect": sorted({r.SocialAccount.account_name for r in rows
                             if r.SocialAccount.platform in SUPPORTED and r.SocialAccount.is_active
                             and _denied(r.SocialAccount)}),
    }
