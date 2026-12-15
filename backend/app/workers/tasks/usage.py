"""Nightly usage count and the alerts it raises (Beat, 00:30 UTC).

`usage_daily` gets one row per workspace, UTC day and metric, counted twice
where both counts exist:

- `actual_value`: from the real tables (posts, publish_jobs, post_media);
- `logged_value`: from `usage_logs`, which is what plan limits are enforced
  against.

When the real tables hold MORE than the log for a day, some code path did
the work without logging it, and limits are not being enforced for it. Fewer
is normal: posts and media can be deleted after they were logged.

Stock metrics (brands, members, connected accounts, stored media) are a
snapshot taken when the job runs, so they are written only for yesterday and
today, never when an older day is recounted.

Alerts go to `admin_alerts`, one live row per subject: while an alert is
open or acknowledged the job refreshes it instead of adding another. After
staff resolve it, the next run opens a new one only if the cause is still
there.

- over_limit         same rule as the staff Usage report (admin/content.py)
- usage_mismatch     real tables above the usage log for a day
- usage_spike        posts created on the day far above the 7 days before
- high_failure_rate  most of a workspace's publish jobs on the day failed

Re-running a day replaces its rows, so the job is safe to run twice.
"""
import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.features import FEATURES
from app.db.session import worker_session
from app.models import (
    AdminAlert, AdminAlertType, AlertSeverity, Brand, FeatureValueType, JobStatus, OperationType, Post, PostMedia,
    PublishJob, SocialAccount, UsageDaily, UsageLog, Workspace, WorkspaceMember,
)
from app.services.features import resolve_features_bulk_sync
from app.workers.celery_app import celery_app
from app.workers.tasks.approvals import _setting

logger = logging.getLogger(__name__)

_LIMIT_KEYS = tuple(f.key for f in FEATURES if f.value_type == FeatureValueType.LIMIT)
_MB = 1024 * 1024
_FAILED = (JobStatus.FAILED, JobStatus.NEEDS_REVIEW)
_FINISHED = (JobStatus.COMPLETED, *_FAILED)


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def _by_workspace(db, stmt) -> dict:
    return {ws: int(value or 0) for ws, value in db.execute(stmt).all()}


def _raise(db, *, alert_type: AdminAlertType, dedupe_key: str, workspace_id, details: dict,
           severity: AlertSeverity = AlertSeverity.WARNING) -> None:
    """One live alert per subject: refresh it instead of inserting a duplicate."""
    stmt = pg_insert(AdminAlert).values(
        alert_type=alert_type, severity=severity, details=details, dedupe_key=dedupe_key[:200],
        workspace_id=workspace_id,
    )
    db.execute(stmt.on_conflict_do_update(
        index_elements=[AdminAlert.dedupe_key], index_where=AdminAlert.status != "resolved",
        set_={"details": stmt.excluded.details, "severity": stmt.excluded.severity, "last_seen_at": func.now()},
    ))


def _flow_counts(db, start: datetime, end: datetime) -> dict[str, tuple[dict, dict | None]]:
    """Things that happened during the day: {metric: (actual, logged or None)}."""
    def logged(operation: OperationType):
        return (select(UsageLog.workspace_id, func.count(UsageLog.id))
                .where(UsageLog.operation == operation, UsageLog.created_at >= start, UsageLog.created_at < end)
                .group_by(UsageLog.workspace_id))

    def jobs(statuses):
        return (select(SocialAccount.workspace_id, func.count(PublishJob.id))
                .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
                .where(PublishJob.status.in_(statuses),
                       PublishJob.processed_at >= start, PublishJob.processed_at < end)
                .group_by(SocialAccount.workspace_id))

    counts = {
        "posts_created": (
            _by_workspace(db, select(Brand.workspace_id, func.count(Post.id))
                          .join(Brand, Brand.id == Post.brand_id)
                          .where(Post.created_at >= start, Post.created_at < end)
                          .group_by(Brand.workspace_id)),
            _by_workspace(db, logged(OperationType.POST_CREATED)),
        ),
        "posts_published": (
            _by_workspace(db, jobs((JobStatus.COMPLETED,))),
            _by_workspace(db, logged(OperationType.POST_PUBLISHED)),
        ),
        "media_uploaded_bytes": (
            _by_workspace(db, select(Brand.workspace_id,
                                     func.sum(PostMedia.meta["file_size"].as_integer()))
                          .join(Post, Post.id == PostMedia.post_id).join(Brand, Brand.id == Post.brand_id)
                          .where(PostMedia.created_at >= start, PostMedia.created_at < end)
                          .group_by(Brand.workspace_id)),
            _by_workspace(db, select(UsageLog.workspace_id, func.sum(UsageLog.meta["bytes"].as_integer()))
                          .where(UsageLog.operation == OperationType.MEDIA_UPLOADED,
                                 UsageLog.created_at >= start, UsageLog.created_at < end)
                          .group_by(UsageLog.workspace_id)),
        ),
        "publish_jobs_finished": (_by_workspace(db, jobs(_FINISHED)), None),
        "publish_jobs_failed": (_by_workspace(db, jobs(_FAILED)), None),
    }
    # Published per network, for billing and support questions ("how much Instagram?").
    per_platform = db.execute(
        select(SocialAccount.workspace_id, SocialAccount.platform, func.count(PublishJob.id))
        .join(SocialAccount, SocialAccount.id == PublishJob.social_account_id)
        .where(PublishJob.status == JobStatus.COMPLETED,
               PublishJob.processed_at >= start, PublishJob.processed_at < end)
        .group_by(SocialAccount.workspace_id, SocialAccount.platform)
    ).all()
    for ws, platform, value in per_platform:
        counts.setdefault(f"posts_published_{platform.value}", ({}, None))[0][ws] = int(value)
    return counts


def _stock_counts(db, workspace_ids: list) -> dict[str, dict]:
    """What a workspace holds right now: {metric: {workspace_id: value}}."""
    return {
        "brands": _by_workspace(db, select(Brand.workspace_id, func.count(Brand.id))
                                .where(Brand.is_active.is_(True)).group_by(Brand.workspace_id)),
        "members": _by_workspace(db, select(WorkspaceMember.workspace_id, func.count(WorkspaceMember.id))
                                 .group_by(WorkspaceMember.workspace_id)),
        "social_accounts": _by_workspace(db, select(SocialAccount.workspace_id, func.count(SocialAccount.id))
                                         .where(SocialAccount.is_active.is_(True))
                                         .group_by(SocialAccount.workspace_id)),
        "media_stored_bytes": _by_workspace(
            db, select(Brand.workspace_id, func.sum(PostMedia.meta["file_size"].as_integer()))
            .join(Post, Post.id == PostMedia.post_id).join(Brand, Brand.id == Post.brand_id)
            .group_by(Brand.workspace_id)),
    }


def _posts_this_month(db, now: datetime) -> tuple[dict, dict]:
    """(logged, in the table) for the calendar month so far: the plan limit's two counts."""
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    logged = _by_workspace(db, select(UsageLog.workspace_id, func.count(UsageLog.id))
                           .where(UsageLog.operation == OperationType.POST_CREATED,
                                  UsageLog.created_at >= month_start)
                           .group_by(UsageLog.workspace_id))
    table = _by_workspace(db, select(Brand.workspace_id, func.count(Post.id))
                          .join(Brand, Brand.id == Post.brand_id)
                          .where(Post.created_at >= month_start).group_by(Brand.workspace_id))
    return logged, table


def _check_limits(db, workspace_ids: list, stock: dict, now: datetime) -> int:
    """Same rule as the staff Usage report: above a limit, or using a limit that is off."""
    limits = resolve_features_bulk_sync(db, workspace_ids, _LIMIT_KEYS)
    logged, table = _posts_this_month(db, now)
    month = now.strftime("%Y-%m")
    raised = 0
    for ws in workspace_ids:
        used = {
            "max_brands": stock["brands"].get(ws, 0),
            "max_members": stock["members"].get(ws, 0),
            "max_social_accounts": stock["social_accounts"].get(ws, 0),
            # The larger of the two counts: a post missing from the log still counts.
            "max_posts_per_month": max(logged.get(ws, 0), table.get(ws, 0)),
            "max_storage_mb": round(stock["media_stored_bytes"].get(ws, 0) / _MB, 2),
        }
        for key, amount in used.items():
            value = limits[ws][key]
            if not amount or (value.enabled and (value.limit is None or amount <= value.limit)):
                continue
            # A monthly limit gets one alert per month; the others one per subject.
            dedupe = f"over_limit:{ws}:{key}:{month}" if key == "max_posts_per_month" else f"over_limit:{ws}:{key}"
            _raise(db, alert_type=AdminAlertType.OVER_LIMIT, dedupe_key=dedupe, workspace_id=ws,
                   details={"metric": key, "limit": value.limit if value.enabled else 0, "actual": amount,
                            "checked_at": now.isoformat(timespec="seconds")})
            raised += 1
    return raised


def _check_day(db, day: date, flow: dict) -> int:
    """Mismatches, spikes and failure rates for one day."""
    raised = 0
    month = day.strftime("%Y-%m")
    for metric, (actual, logged) in flow.items():
        if logged is None:
            continue
        for ws, value in actual.items():
            if value > logged.get(ws, 0):
                _raise(db, alert_type=AdminAlertType.USAGE_MISMATCH, workspace_id=ws,
                       dedupe_key=f"usage_mismatch:{ws}:{metric}:{month}",
                       details={"metric": metric, "day": day.isoformat(), "actual": value,
                                "logged": logged.get(ws, 0)})
                raised += 1

    # Spike: posts created on the day against the daily average of the 7 days before.
    factor = _setting(db, "usage_spike_factor")
    floor = _setting(db, "usage_spike_min_posts")
    start, _ = _bounds(day)
    week = _by_workspace(db, select(Brand.workspace_id, func.count(Post.id))
                         .join(Brand, Brand.id == Post.brand_id)
                         .where(Post.created_at >= start - timedelta(days=7), Post.created_at < start)
                         .group_by(Brand.workspace_id))
    for ws, value in flow["posts_created"][0].items():
        average = week.get(ws, 0) / 7
        if value >= floor and value >= factor * max(average, 1):
            _raise(db, alert_type=AdminAlertType.USAGE_SPIKE, workspace_id=ws, severity=AlertSeverity.INFO,
                   dedupe_key=f"usage_spike:{ws}",
                   details={"metric": "posts_created", "day": day.isoformat(), "actual": value,
                            "daily_average_before": round(average, 1), "factor": factor})
            raised += 1

    # Failure rate: most of the day's finished publish jobs failed or need review.
    percent = _setting(db, "failure_alert_percent")
    minimum = _setting(db, "failure_alert_min_jobs")
    finished, failed = flow["publish_jobs_finished"][0], flow["publish_jobs_failed"][0]
    for ws, total in finished.items():
        bad = failed.get(ws, 0)
        if total >= minimum and bad * 100 >= percent * total:
            _raise(db, alert_type=AdminAlertType.HIGH_FAILURE_RATE, workspace_id=ws,
                   dedupe_key=f"high_failure_rate:{ws}",
                   details={"day": day.isoformat(), "failed": bad, "finished": total,
                            "percent": round(bad * 100 / total)})
            raised += 1
    return raised


def count_usage(day: date, now: datetime | None = None) -> dict:
    """Count one UTC day and raise its alerts. Safe to run again for the same day."""
    now = now or datetime.now(timezone.utc)
    start, end = _bounds(day)
    snapshot = day >= now.date() - timedelta(days=1)
    with worker_session() as db:
        workspace_ids = list(db.scalars(select(Workspace.id)).all())
        flow = _flow_counts(db, start, end)
        stock = _stock_counts(db, workspace_ids) if snapshot else {}

        rows = []
        for metric, (actual, logged) in flow.items():
            for ws in set(actual) | set(logged or {}):
                value = actual.get(ws, 0)
                logged_value = None if logged is None else logged.get(ws, 0)
                if value or logged_value:
                    rows.append({"workspace_id": ws, "day": day, "metric": metric,
                                 "actual_value": value, "logged_value": logged_value})
        for metric, values in stock.items():
            rows.extend({"workspace_id": ws, "day": day, "metric": metric,
                         "actual_value": values.get(ws, 0), "logged_value": None} for ws in workspace_ids)

        db.execute(delete(UsageDaily).where(UsageDaily.day == day))
        if rows:
            db.execute(pg_insert(UsageDaily), rows)

        alerts = _check_day(db, day, flow)
        if snapshot:
            alerts += _check_limits(db, workspace_ids, stock, now)
    logger.info("[Usage] %s: %d rows, %d alert(s) raised or refreshed", day, len(rows), alerts)
    return {"day": day.isoformat(), "rows": len(rows), "alerts": alerts}


@celery_app.task(name="app.workers.tasks.usage.count_daily_usage")
def count_daily_usage(day: str | None = None) -> dict:
    """Beat runs this just after midnight UTC for the day that ended. Staff can
    recount any day: `count_daily_usage.delay("2026-12-01")`."""
    target = date.fromisoformat(day) if day else datetime.now(timezone.utc).date() - timedelta(days=1)
    return count_usage(target)
