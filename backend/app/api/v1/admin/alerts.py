"""Admin: alerts raised by the nightly usage check and the client-link abuse
scan. Staff read them, acknowledge them and resolve them; nothing else can
change an alert (the admin database role may only update its status fields).

The audit row is written without a workspace: an alert is staff's own work
list, not a change to the customer's account, so it stays out of the
customer's audit log.
"""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin.common import admin_audit, not_found, paging
from app.core.dependencies import require_super_admin
from app.db.session import get_admin_db
from app.models import AdminAlert, AdminAlertType, AlertStatus, AuditAction, User, Workspace
from app.schemas.admin import AdminAlertList, AdminAlertRow, AdminAlertUpdate

router = APIRouter()

# Which way an alert may move. Resolved is final: a cause that is still there
# comes back as a new alert at the next check.
_NEXT = {
    AlertStatus.OPEN: {AlertStatus.ACKNOWLEDGED, AlertStatus.RESOLVED},
    AlertStatus.ACKNOWLEDGED: {AlertStatus.RESOLVED},
    AlertStatus.RESOLVED: set(),
}


def _row(alert: AdminAlert, workspace_name: str | None) -> AdminAlertRow:
    return AdminAlertRow(
        id=alert.id, alert_type=alert.alert_type.value, severity=alert.severity.value, status=alert.status.value,
        workspace_id=alert.workspace_id, workspace_name=workspace_name, details=alert.details or {},
        first_seen_at=alert.first_seen_at, last_seen_at=alert.last_seen_at, resolved_at=alert.resolved_at,
        resolution_note=alert.resolution_note,
    )


@router.get("/alerts", response_model=AdminAlertList)
async def list_alerts(
    state: Literal["live", "open", "acknowledged", "resolved", "all"] = Query(
        "live", description="live = open or acknowledged"),
    alert_type: AdminAlertType | None = Query(None),
    workspace_id: UUID | None = Query(None),
    page_limit: tuple[int, int] = Depends(paging),
    db: AsyncSession = Depends(get_admin_db),
):
    page, limit = page_limit
    a = AdminAlert
    conditions = []
    if state == "live":
        conditions.append(a.status != AlertStatus.RESOLVED)
    elif state != "all":
        conditions.append(a.status == AlertStatus(state))
    if alert_type:
        conditions.append(a.alert_type == alert_type)
    if workspace_id:
        conditions.append(a.workspace_id == workspace_id)

    total = await db.scalar(select(func.count(a.id)).where(*conditions))
    rows = await db.execute(
        select(a, Workspace.name).outerjoin(Workspace, Workspace.id == a.workspace_id).where(*conditions)
        # Open before acknowledged, then the most recently seen first.
        .order_by((a.status == AlertStatus.ACKNOWLEDGED).asc(), a.last_seen_at.desc(), a.id)
        .offset((page - 1) * limit).limit(limit)
    )
    return AdminAlertList(items=[_row(alert, name) for alert, name in rows.all()],
                          total=total, page=page, limit=limit)


@router.patch("/alerts/{alert_id}", response_model=AdminAlertRow)
async def update_alert(alert_id: UUID, req: AdminAlertUpdate, request: Request,
                       db: AsyncSession = Depends(get_admin_db), admin: User = Depends(require_super_admin)):
    alert = await db.scalar(select(AdminAlert).where(AdminAlert.id == alert_id).with_for_update())
    if alert is None:
        raise not_found("Alert")
    target = AlertStatus(req.status)
    if target not in _NEXT[alert.status]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"This alert is already {alert.status.value}.")
    before = alert.status.value
    alert.status = target
    if target == AlertStatus.RESOLVED:
        alert.resolved_at = datetime.now(timezone.utc)
        alert.resolved_by_user_id = admin.id
        alert.resolution_note = req.reason
    admin_audit(db, admin, request, action=AuditAction.ALERT_UPDATE, entity_type="AdminAlert",
                entity_id=alert.id, changes={"before": {"status": before}, "after": {"status": target.value},
                                             "alert_type": alert.alert_type.value,
                                             "alert_workspace_id": str(alert.workspace_id) if alert.workspace_id else None},
                reason=req.reason)
    await db.commit()
    name = await db.scalar(select(Workspace.name).where(Workspace.id == alert.workspace_id)) if alert.workspace_id else None
    return _row(alert, name)
