"""The monthly brand report and performance numbers (docs/post_types_reports_ai_plan.md §3)."""
from datetime import datetime, timezone
from typing import List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_brand_access, get_current_user, get_post_access, get_workspace_member
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import User, Workspace
from app.services import metrics, reports
from app.services.approval_deadlines import valid_zone
from app.services.features import get_feature, require_feature
from app.services.storage import brand_logo_url

router = APIRouter(tags=["Reports"], dependencies=[Depends(workspace_rate_limit)])


class ReportChannelCount(BaseModel):
    platform: str
    posts: int


class PostNumbers(BaseModel):
    """What the platform last told us. None = it doesn't give this number."""
    fetched_at: datetime
    views: Optional[int] = None
    reach: Optional[int] = None
    likes: Optional[int] = None
    comments: Optional[int] = None
    shares: Optional[int] = None
    saves: Optional[int] = None
    clicks: Optional[int] = None


class NumbersTotal(BaseModel):
    """Added up over `measured` of `placements` (a post on one account).
    Reach is left out: the same person counts once per post, so a sum is wrong."""
    placements: int
    measured: int
    views: Optional[int] = None
    likes: Optional[int] = None
    comments: Optional[int] = None
    shares: Optional[int] = None
    saves: Optional[int] = None


class ReportPlacement(BaseModel):
    platform: str
    account_name: Optional[str] = None
    url: Optional[str] = None
    published_at: datetime
    numbers: Optional[PostNumbers] = None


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
    performance: Optional[NumbersTotal] = None   # None = not part of this plan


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
    numbers = await get_feature(db, brand.workspace_id, metrics.FEATURE)
    return MonthlyReportResponse(
        brand_id=brand.id, brand_name=brand.name, brand_logo_url=brand_logo_url(brand),
        agency_name=workspace.name, agency_logo_url=workspace.logo_url,
        **await reports.monthly_report(db, brand.id, month, zone, with_numbers=numbers.enabled),
    )


# ── Performance numbers ────────────────────────────────────────────────
class PostPlacementNumbers(BaseModel):
    job_id: UUID
    platform: str
    account_name: Optional[str] = None
    published_at: datetime
    # ok | pending (too early) | reconnect | not_offered (LinkedIn, X) |
    # too_few (a Story with under five viewers) | unavailable
    state: Literal["ok", "pending", "reconnect", "not_offered", "too_few", "unavailable"]
    numbers: Optional[PostNumbers] = None


class ChannelNumbers(NumbersTotal):
    platform: str


class WeekdayNumbers(BaseModel):
    weekday: int                  # 0 = Monday
    posts: int
    average_views: int


class TopPost(BaseModel):
    post_id: UUID
    title: Optional[str] = None
    caption: str
    brand_name: str
    published_at: datetime
    platforms: List[str]
    views: int
    interactions: int             # likes + comments + shares + saves


class AnalyticsResponse(BaseModel):
    days: int
    starts_at: datetime
    posts: int
    totals: NumbersTotal
    channels: List[ChannelNumbers]
    weekdays: List[WeekdayNumbers]
    top_posts: List[TopPost]
    reconnect: List[str]          # accounts that must be connected again to give numbers


@router.get("/posts/{post_id}/metrics", response_model=List[PostPlacementNumbers])
async def post_metrics(post_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """The numbers of one post, per account it was published to."""
    post = await get_post_access(post_id, db, user)
    workspace_id = await metrics.workspace_of(db, post)
    await require_feature(db, workspace_id, metrics.FEATURE)
    return await metrics.for_post(db, post.id)


@router.get("/workspaces/{workspace_id}/analytics", response_model=AnalyticsResponse)
async def workspace_analytics(
    workspace_id: UUID,
    days: int = Query(30, description="7, 30 or 90"),
    brand_id: Optional[UUID] = Query(None),
    tz: str = Query("UTC", max_length=50, description="IANA time zone that decides the weekday"),
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
):
    """How the posts published in the last `days` days did, with their newest numbers."""
    await get_workspace_member(workspace_id, db, user)
    if days not in (7, 30, 90):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose 7, 30 or 90 days.")
    if brand_id is not None:
        brand = await get_brand_access(brand_id, db, user)
        if brand.workspace_id != workspace_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Brand not found.")
    await require_feature(db, workspace_id, metrics.FEATURE)
    return await metrics.analytics(db, workspace_id, days=days, brand_id=brand_id, zone=valid_zone(tz) or "UTC")
