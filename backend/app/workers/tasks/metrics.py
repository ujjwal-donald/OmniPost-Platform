"""Collect the numbers of published posts (Beat, every 15 minutes).

A post is read once at each age: 1 hour, 1, 3, 7, 14 and 30 days; a Story,
whose numbers vanish after 24 hours, at 1, 6 and 23 hours. Each age is a
window, so a worker that was off reads the current age and skips the missed
ones. A refusal is written down and not repeated until the next age; no
answer at all is tried again on later runs, for up to three hours.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.db.session import worker_session
from app.models import (
    JobStatus, PostMetricSnapshot, PublishJob, SocialAccount, Workspace, WorkspaceStatus,
)
from app.services import insights
from app.services.encryption import decrypt_token
from app.services.features import resolve_features_bulk_sync
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

FEATURE = "post_analytics"
# stage -> [from, until) in hours after publishing
STAGES = {"1h": (1, 24), "24h": (24, 72), "3d": (72, 168), "7d": (168, 336), "14d": (336, 720), "30d": (720, 792)}
STORY_STAGES = {"1h": (1, 6), "6h": (6, 23), "23h": (23, 24)}
TRY_AGAIN_FOR = timedelta(hours=3)
MAX_PER_RUN = 150


def _due(db, now: datetime) -> list[tuple]:
    """(job id, stage, when the stage began), longest waiting first."""
    active = list(db.scalars(select(Workspace.id).where(Workspace.status == WorkspaceStatus.ACTIVE)))
    values = resolve_features_bulk_sync(db, active, (FEATURE,)) if active else {}
    workspaces = [ws for ws in active if values[ws][FEATURE].enabled]
    if not workspaces:
        return []
    is_story = func.coalesce(PublishJob.result["format"].astext, "feed") == "story"
    due: list[tuple] = []
    for stages, which in ((STAGES, ~is_story), (STORY_STAGES, is_story)):
        for stage, (start, end) in stages.items():
            done = select(PostMetricSnapshot.id).where(
                PostMetricSnapshot.publish_job_id == PublishJob.id, PostMetricSnapshot.stage == stage).exists()
            rows = db.execute(
                select(PublishJob.id, PublishJob.processed_at)
                .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
                .where(
                    PublishJob.status == JobStatus.COMPLETED, which, ~done,
                    PublishJob.processed_at <= now - timedelta(hours=start),
                    PublishJob.processed_at > now - timedelta(hours=end),
                    PublishJob.result["platform_post_id"].astext.is_not(None),
                    SocialAccount.platform.in_(insights.SUPPORTED),
                    SocialAccount.is_active.is_(True), SocialAccount.needs_reauth.is_(False),
                    or_(SocialAccount.platform_metadata["insights_denied"].astext.is_(None),
                        SocialAccount.platform_metadata["insights_denied"].astext != "true"),
                    SocialAccount.workspace_id.in_(workspaces),
                )
                .order_by(PublishJob.processed_at).limit(MAX_PER_RUN)
            ).all()
            due += [(job_id, stage, at + timedelta(hours=start)) for job_id, at in rows]
    return sorted(due, key=lambda d: d[2])[:MAX_PER_RUN]


def _save(db, job_id, stage: str, *, numbers: dict | None = None, error: str | None = None) -> None:
    db.execute(pg_insert(PostMetricSnapshot).values(
        publish_job_id=job_id, stage=stage, error=error, **(numbers or {}),
    ).on_conflict_do_nothing(constraint="uq_post_metric_job_stage"))


@celery_app.task(name="app.workers.tasks.metrics.collect_post_metrics")
def collect_post_metrics() -> dict:
    now = datetime.now(timezone.utc)
    counts = {"saved": 0, "refused": 0, "later": 0}
    if settings.is_production and not settings.META_INSIGHTS_ENABLED:
        return counts         # nothing could be read yet
    with worker_session() as db:
        due = _due(db, now)
        db.commit()
        resting: set = set()      # accounts to leave alone for the rest of this run
        for job_id, stage, began in due:
            row = db.execute(
                select(PublishJob, SocialAccount).join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
                .where(PublishJob.id == job_id)).one_or_none()
            if row is None or row.SocialAccount.id in resting:
                counts["later"] += row is not None
                continue
            job, account = row
            try:
                token = decrypt_token(account.access_token_encrypted)
            except Exception as exc:  # noqa: BLE001 — one unreadable key must not stop everyone's numbers
                logger.error("[Metrics] account %s: %s", account.id, type(exc).__name__)
                resting.add(account.id)
                continue
            if not token.startswith("mock-") and not settings.META_INSIGHTS_ENABLED:
                continue          # the permissions aren't asked for yet, so every call would be refused
            ask = dict(platform=account.platform, post_id=job.result["platform_post_id"], access_token=token,
                       account_metadata=dict(account.platform_metadata or {}),
                       post_format=job.result.get("format") or "feed",
                       age_hours=(now - job.processed_at).total_seconds() / 3600)
            db.commit()           # no open transaction while the platform answers
            try:
                try:
                    numbers = insights.fetch(**ask)
                except insights.InsightsError:
                    raise
                except Exception as exc:  # noqa: BLE001 — an answer in a shape we didn't expect
                    logger.error("[Metrics] job %s: %s", job_id, type(exc).__name__)
                    raise insights.InsightsError("refused") from None
            except insights.InsightsError as exc:
                db.refresh(account)      # it may have been disconnected or erased meanwhile
                if not account.is_active:
                    continue
                if exc.kind in ("limited", "transient") and now - began < TRY_AGAIN_FOR:
                    if exc.kind == "limited":
                        resting.add(account.id)
                    counts["later"] += 1
                    continue
                if exc.kind == "permission":
                    # Connected before we asked for this permission. Publishing still works.
                    account.platform_metadata = {**(account.platform_metadata or {}), "insights_denied": True}
                    resting.add(account.id)
                elif exc.kind == "auth":
                    account.needs_reauth = True
                    resting.add(account.id)
                else:
                    _save(db, job_id, stage, error=exc.kind)
                counts["refused"] += 1
            else:
                db.refresh(account)
                if not account.is_active:
                    continue
                _save(db, job_id, stage, numbers=numbers)
                counts["saved"] += 1
            db.commit()
    if any(counts.values()):
        logger.info("[Metrics] %s", counts)
    return counts
