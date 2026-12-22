"""The monthly brand report (docs/post_types_reports_ai_plan.md §3)."""
from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_brand_access, get_current_user
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import User, Workspace
from app.services import reports
from app.services.approval_deadlines import valid_zone
from app.services.features import require_feature
from app.services.storage import brand_logo_url

router = APIRouter(tags=["Reports"], dependencies=[Depends(workspace_rate_limit)])


class ReportChannelCount(BaseModel):
    platform: str
    posts: int


class ReportPlacement(BaseModel):
    platform: str
    account_name: Optional[str] = None
    url: Optional[str] = None
    published_at: datetime


class ReportPost(BaseModel):
    post_id: UUID
    title: Optional[str] = None
    caption: str
    image_url: Optional[str] = None
    published_at: datetime
    channels: List[ReportPlacement]


class ReportApprovals(BaseModel):
    approved: int
    approved_by_client: int
    changes_requested: int
    median_approval_minutes: Optional[float] = None
    with_deadline: int
    on_time: int
    on_time_percent: Optional[int] = None     # None = no approval had a deadline


class ReportPublishing(BaseModel):
    sent: int
    failed: int
    needs_review: int
    success_percent: Optional[int] = None     # None = nothing was sent


class MonthlyReportResponse(BaseModel):
    brand_id: UUID
    brand_name: str
    brand_logo_url: Optional[str] = None
    agency_name: str
    agency_logo_url: Optional[str] = None
    month: str                                # "2026-12"
    timezone: str
    starts_at: datetime
    ends_at: datetime
    generated_at: datetime
    month_finished: bool
    posts_published: int
    previous_posts_published: int
    channels: List[ReportChannelCount]
    approvals: ReportApprovals
    publishing: ReportPublishing
    posts: List[ReportPost]


@router.get("/brands/{brand_id}/report", response_model=MonthlyReportResponse)
async def brand_report(
    brand_id: UUID,
    month: str = Query(..., pattern=r"^20\d{2}-(0[1-9]|1[0-2])$", description="YYYY-MM"),
    tz: str = Query("UTC", max_length=50, description="IANA time zone that decides where the month starts"),
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
):
    brand = await get_brand_access(brand_id, db, user)
    await require_feature(db, brand.workspace_id, "branded_reports")
    zone = valid_zone(tz) or "UTC"
    if reports.month_window(month, zone)[0] > datetime.now(timezone.utc):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That month hasn't started yet.")
    workspace = await db.get(Workspace, brand.workspace_id)
    return MonthlyReportResponse(
        brand_id=brand.id, brand_name=brand.name, brand_logo_url=brand_logo_url(brand),
        agency_name=workspace.name, agency_logo_url=workspace.logo_url,
        **await reports.monthly_report(db, brand.id, month, zone),
    )
