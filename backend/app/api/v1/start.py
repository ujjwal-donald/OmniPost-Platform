"""Everything the web app's frame needs when it opens, in one request.

The menu, the brand picker, the bell and the "to fix" count used to ask seven
questions on every page load. This is the same data from the same functions,
so each part keeps its own access check; the separate routes stay for
refreshing one part later.
"""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.approvals import unread_count
from app.api.v1.brands import list_brands
from app.api.v1.social_accounts import list_accounts
from app.api.v1.workspaces import list_members, list_my_workspaces, workspace_features
from app.core.dependencies import get_current_user
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import Brand, Post, PostStatus, User
from app.schemas.schemas import (
    BrandResponse, MemberResponse, SocialAccountResponse, WorkspaceFeaturesResponse, WorkspaceResponse,
)

router = APIRouter(tags=["Workspaces"], dependencies=[Depends(workspace_rate_limit)])


class StartWorkspace(BaseModel):
    id: UUID
    brands: list[BrandResponse]
    members: list[MemberResponse]
    accounts: list[SocialAccountResponse]
    features: WorkspaceFeaturesResponse
    pending_approval: int      # posts waiting for approval, all brands
    unread: int                # my unread notifications


class StartResponse(BaseModel):
    workspaces: list[WorkspaceResponse]
    open: Optional[StartWorkspace] = None    # None = not in any workspace


@router.get("/start", response_model=StartResponse)
async def start(
    workspace_id: Optional[UUID] = Query(None, description="The one opened last; if it isn't mine, my newest"),
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
):
    workspaces = await list_my_workspaces(db, user)
    if not workspaces:
        return StartResponse(workspaces=[])
    ws = next((w.id for w in workspaces if w.id == workspace_id), workspaces[0].id)
    return StartResponse(workspaces=workspaces, open=StartWorkspace(
        id=ws,
        brands=await list_brands(ws, db, user),
        members=await list_members(ws, db, user),
        accounts=await list_accounts(ws, db, user),
        features=await workspace_features(ws, db, user),
        pending_approval=await db.scalar(
            select(func.count(Post.id)).join(Brand, Brand.id == Post.brand_id)
            .where(Brand.workspace_id == ws, Post.status == PostStatus.PENDING_APPROVAL)) or 0,
        unread=(await unread_count(ws, db, user)).unread,
    ))
