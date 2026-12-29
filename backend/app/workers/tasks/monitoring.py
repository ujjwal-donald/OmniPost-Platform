"""Publishing health check, every 5 minutes; database backups, every hour.

The two symptoms that mean customers' posts are not going out:
- jobs still QUEUED well after their time: the scheduler (beat) or the
  workers are down, or messages are being lost;
- many jobs FAILED recently: a platform outage, an expired app token, a bug.

Each is logged at ERROR, which Sentry (when SENTRY_DSN is set) turns into an
alert. Logged once per run while the problem lasts, so it can't be missed.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update

from app.config import settings
from app.db.session import worker_session
from app.models import AdminAlert, AdminAlertType, AlertSeverity, AlertStatus, BackupRun, JobStatus, PublishJob
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

OVERDUE_AFTER = timedelta(minutes=10)
FAILURE_WINDOW = timedelta(hours=1)
FAILURE_ALERT_COUNT = 5


@celery_app.task(name="app.workers.tasks.monitoring.check_publishing_health")
def check_publishing_health() -> dict:
    now = datetime.now(timezone.utc)
    with worker_session() as db:
        overdue, oldest = db.execute(
            select(func.count(), func.min(PublishJob.scheduled_for)).where(
                PublishJob.status == JobStatus.QUEUED,
                PublishJob.scheduled_for <= now - OVERDUE_AFTER,
            )
        ).one()
        failed = db.scalar(
            select(func.count()).where(
                PublishJob.status.in_([JobStatus.FAILED, JobStatus.NEEDS_REVIEW]),
                PublishJob.processed_at >= now - FAILURE_WINDOW,
            )
        )

    if overdue:
        late_minutes = int((now - oldest).total_seconds() // 60)
        logger.error("[Health] %d publish job(s) overdue, oldest %d min late: are beat and the workers running?",
                     overdue, late_minutes)
    if failed >= FAILURE_ALERT_COUNT:
        logger.error("[Health] %d publish job(s) failed or need review in the last hour", failed)
    return {"overdue": overdue, "failed_last_hour": failed}


@celery_app.task(name="app.workers.tasks.monitoring.check_backups")
def check_backups() -> dict:
    """A backup that quietly stopped is found on the day it is needed. So: an
    alert in the staff console (and in Sentry) while the newest one, or its copy
    in the second place, is too old. It resolves itself when backups work again."""
    from app.workers.tasks.approvals import _raise_alert

    if not settings.BACKUP_ALERT_HOURS:
        return {"checked": False}
    limit = datetime.now(timezone.utc) - timedelta(hours=settings.BACKUP_ALERT_HOURS)
    late = []
    with worker_session() as db:
        made = db.scalar(select(func.max(BackupRun.finished_at)).where(BackupRun.file_name.is_not(None)))
        # When the backup itself was made: copying an old one again doesn't make it fresh.
        copied = db.scalar(select(func.max(BackupRun.finished_at)).where(BackupRun.stored_offsite_at.is_not(None)))
        problem = db.scalar(select(BackupRun.error).where(BackupRun.error.is_not(None), BackupRun.finished_at >= limit)
                            .order_by(BackupRun.finished_at.desc()).limit(1))
        for what, last in (("backup", made), ("copy", copied)):
            key = f"backup_missing:{what}"
            if last is not None and last >= limit:
                db.execute(update(AdminAlert).where(AdminAlert.dedupe_key == key, AdminAlert.status != AlertStatus.RESOLVED)
                           .values(status=AlertStatus.RESOLVED, resolved_at=func.now(),
                                   resolution_note="Backups work again (closed automatically)."))
                continue
            late.append(what)
            _raise_alert(db, alert_type=AdminAlertType.BACKUP_MISSING, dedupe_key=key, severity=AlertSeverity.CRITICAL,
                         details={"what": what, "last": last.isoformat() if last else None,
                                  "limit_hours": settings.BACKUP_ALERT_HOURS, "problem": problem})
    for what in late:
        logger.error("[Health] no fresh database backup (%s) within %d hours: see `docker compose logs backup`",
                     what, settings.BACKUP_ALERT_HOURS)
    return {"checked": True, "late": late}
