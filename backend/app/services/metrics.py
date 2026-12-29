"""The numbers of published posts, as the screens show them. Collected by
app/workers/tasks/metrics.py; read here. A number nobody gave us is None."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import Numeric, String, cast, func, literal, null, select, text, true, union_all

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
    """Added up by the database: a busy agency has thousands of posts in 90 days."""
    start = datetime.now(timezone.utc) - timedelta(days=days)
    in_range = [Brand.workspace_id == workspace_id, PublishJob.status == JobStatus.COMPLETED,
                PublishJob.processed_at >= start]
    if brand_id is not None:
        in_range.append(Post.brand_id == brand_id)

    def placements(*columns):
        """One row per publish job in range: a post on one account."""
        return (select(*columns).select_from(PublishJob)
                .join(Post, Post.id == PublishJob.post_id).join(Brand, Brand.id == Post.brand_id)
                .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id).where(*in_range))

    s = PostMetricSnapshot
    newest = (select(s.id, *(getattr(s, m) for m in SUMMED))
              .where(s.publish_job_id == PublishJob.id, s.error.is_(None))
              .order_by(s.fetched_at.desc()).limit(1).lateral("newest"))
    placed = placements(PublishJob.post_id, SocialAccount.platform, PublishJob.processed_at, *newest.c)
    placed = placed.outerjoin(newest, true()).cte("placed")
    per_post = select(
        placed.c.post_id, func.min(placed.c.processed_at).label("at"), func.sum(placed.c.views).label("views"),
        func.sum(sum((func.coalesce(placed.c[m], 0) for m in INTERACTIONS[1:]),
                     func.coalesce(placed.c[INTERACTIONS[0]], 0))).label("interactions"),
    ).group_by(placed.c.post_id).cte("per_post")
    weekday = func.extract("isodow", func.timezone(zone, per_post.c.at))
    top = (select(per_post).where(per_post.c.views.is_not(None))
           .order_by(per_post.c.views.desc(), per_post.c.interactions.desc(), per_post.c.at, per_post.c.post_id)
           .limit(TOP_POSTS).subquery("top"))

    def row(kind: str, key, n, measured=None, **sums):
        blank = cast(null(), Numeric)
        return select(literal(kind).label("kind"), cast(key, String).label("key"), n.label("n"),
                      (blank if measured is None else measured).label("measured"),
                      *(sums.get(m, blank).label(m) for m in (*SUMMED, "interactions")))

    rows = (await db.execute(union_all(
        row("channel", placed.c.platform, func.count(), func.count(placed.c.id),
            **{m: func.sum(placed.c[m]) for m in SUMMED}).group_by(placed.c.platform),
        row("posts", literal(""), func.count()).select_from(per_post),
        # By position: the time zone is a bound value, so two copies of it are not "the same" to PostgreSQL.
        row("weekday", weekday, func.count(), views=func.sum(per_post.c.views))
        .where(per_post.c.views.is_not(None)).group_by(text("2")),
        row("top", top.c.post_id, literal(1), views=top.c.views, interactions=top.c.interactions),
    ))).all()
    of = defaultdict(list)
    for r in rows:
        of[r.kind].append(r)

    def whole(value) -> int | None:
        return None if value is None else int(value)

    channels = [{"platform": r.key.lower(), "placements": r.n, "measured": int(r.measured),
                 **{m: whole(getattr(r, m)) for m in SUMMED}} for r in of["channel"]]
    best = {UUID(r.key): r for r in of["top"]}
    top_posts: dict[UUID, dict] = {}
    if best:
        for r in (await db.execute(
            placements(PublishJob.post_id, Post.title, Post.caption, Brand.name.label("brand_name"),
                       PublishJob.processed_at, SocialAccount.platform)
            .where(PublishJob.post_id.in_(best)).order_by(PublishJob.processed_at, PublishJob.id)
        )).all():
            post = top_posts.setdefault(r.post_id, {
                "post_id": r.post_id, "title": r.title, "caption": r.caption, "brand_name": r.brand_name,
                "published_at": r.processed_at, "platforms": [],
                "views": int(best[r.post_id].views), "interactions": int(best[r.post_id].interactions)})
            if r.platform.value not in post["platforms"]:
                post["platforms"].append(r.platform.value)
    used = await db.scalars(select(SocialAccount).where(
        SocialAccount.id.in_(placements(PublishJob.social_account_id)),
        SocialAccount.is_active.is_(True), SocialAccount.platform.in_(SUPPORTED)))

    return {
        "days": days, "starts_at": start, "posts": of["posts"][0].n,
        "totals": {"placements": sum(c["placements"] for c in channels), "measured": sum(c["measured"] for c in channels),
                   **{m: _sum(c[m] for c in channels) for m in SUMMED}},
        "channels": sorted(channels, key=lambda c: c["platform"]),
        "weekdays": sorted(({"weekday": int(float(r.key)) - 1, "posts": r.n, "average_views": round(int(r.views) / r.n)}
                            for r in of["weekday"]), key=lambda w: w["weekday"]),
        # The sort is stable, and top_posts is in the order the posts went out.
        "top_posts": sorted(top_posts.values(), key=lambda p: (-p["views"], -p["interactions"])),
        "reconnect": sorted({a.account_name for a in used if _denied(a)}),
    }
