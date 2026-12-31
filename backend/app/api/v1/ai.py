"""AI caption writing: Write with AI, Rewrite, Suggest hashtags.

Every route is scoped to a brand the caller can reach (404 otherwise), so a
draft that isn't saved yet can still use it. The result goes into the editor
as a draft; saving it into a post with `ai_generation_ids` marks the post
AI-assisted. Nothing here publishes or approves anything.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import (
    client_ip, get_brand_access, get_current_user, get_workspace_member, require_role,
)
from app.db.session import get_db
from app.models import AuditAction, User, WorkspaceMember, WorkspaceRole
from app.schemas.ai import (
    AIAllowance, AIHashtagsRequest, AIOption, AIPeopleUsage, AIPersonalLimit, AIPersonUsage, AIPhotoWarning, AIResponse,
    AIRewriteRequest, AIWriteRequest,
)
from app.schemas.schemas import MessageResponse
from app.services.audit import record_audit_event
from app.services.ai import captions, prompts
from app.services.ai.provider import AIProvider, get_ai_provider

router = APIRouter(tags=["AI writing"])


def _response(outcome: captions.Outcome) -> AIResponse:
    return AIResponse(
        generation_id=outcome.generation_id, model=outcome.model,
        options=[AIOption(caption=o.caption, hashtags=o.hashtags, cta=o.cta, problems=o.problems)
                 for o in outcome.options],
        rules_followed=outcome.rules_followed,
        photo_warnings=[AIPhotoWarning(media_id=w.media_id, rule=w.rule, shows=w.shows)
                        for w in outcome.photo_warnings],
    )


@router.get("/workspaces/{workspace_id}/ai/allowance", response_model=AIAllowance)
async def ai_allowance(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    """Whether AI writing can be used in this workspace now, and how much of
    the month's allowance is used. Any member may ask."""
    await get_workspace_member(workspace_id, db, user)
    return AIAllowance(**await captions.allowance(db, workspace_id, user.id))


@router.get("/workspaces/{workspace_id}/ai/people", response_model=AIPeopleUsage)
async def ai_people(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Each team member's AI writing this month and their own limit, for the
    owner and managers. Numbers only: what people asked and got is never stored."""
    caller = await get_workspace_member(workspace_id, db, user)
    require_role(caller, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    usage = await captions.people_usage(db, workspace_id)
    state = await captions.allowance(db, workspace_id, user.id)
    rows = await db.execute(
        select(WorkspaceMember.user_id, WorkspaceMember.role, WorkspaceMember.ai_tokens_per_month,
               User.full_name, User.email)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.joined_at.asc())
    )
    people = []
    for r in rows.all():
        used = usage.get(r.user_id, captions.MonthUsage())
        people.append(AIPersonUsage(
            user_id=r.user_id, full_name=r.full_name, email=r.email, role=r.role.value,
            completed=used.completed, refused=used.refused, failed=used.failed, tokens_used=used.tokens_used,
            limit_tokens=r.ai_tokens_per_month,
        ))
    return AIPeopleUsage(workspace_used_tokens=state["used_tokens"], workspace_limit_tokens=state["limit_tokens"],
                         resets_at=state["resets_at"], people=people)


@router.put("/workspaces/{workspace_id}/members/{member_user_id}/ai-limit", response_model=MessageResponse)
async def set_ai_limit(workspace_id: UUID, member_user_id: UUID, req: AIPersonalLimit, request: Request,
                       db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Set how many AI tokens one person may use per month (null = no limit of
    their own, 0 = no AI writing). The owner sets anyone's; managers set
    members' only, as with roles."""
    caller = await get_workspace_member(workspace_id, db, user)
    require_role(caller, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    target = await db.scalar(select(WorkspaceMember).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == member_user_id))
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't in this workspace.")
    if caller.role != WorkspaceRole.OWNER and target.role != WorkspaceRole.MEMBER:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Only the workspace owner can set the AI limit of the owner or a manager.")
    before = target.ai_tokens_per_month
    if before != req.tokens_per_month:
        target.ai_tokens_per_month = req.tokens_per_month
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="WorkspaceMember", entity_id=member_user_id,
            workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"before": {"ai_tokens_per_month": before}, "after": {"ai_tokens_per_month": req.tokens_per_month}},
            ip_address=client_ip(request),
        )
        await db.commit()
    if req.tokens_per_month is None:
        return MessageResponse(message="No AI limit of their own: they share the workspace's allowance.")
    if req.tokens_per_month == 0:
        return MessageResponse(message="AI writing is switched off for this person.")
    return MessageResponse(message=f"AI limit set to {req.tokens_per_month:,} tokens a month.")


@router.post("/brands/{brand_id}/ai/captions", response_model=AIResponse)
async def write_captions(brand_id: UUID, req: AIWriteRequest, request: Request,
                         db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                         provider: AIProvider | None = Depends(get_ai_provider)):
    """Three post options (caption, hashtags, call to action) from a short
    brief, the post's photos (`media_ids`, read on the server), or both."""
    brand = await get_brand_access(brand_id, db, user)
    outcome = await captions.generate(db, provider, brand=brand, user=user, action="write",
                                      prompt=prompts.write_prompt(req.brief, len(req.media_ids)),
                                      platforms=req.platforms, ip=client_ip(request), media_ids=req.media_ids)
    return _response(outcome)


@router.post("/brands/{brand_id}/ai/rewrite", response_model=AIResponse)
async def rewrite_caption(brand_id: UUID, req: AIRewriteRequest, request: Request,
                          db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                          provider: AIProvider | None = Depends(get_ai_provider)):
    """Three rewrites of a caption: shorter, friendlier, more formal, or in the brand's language."""
    brand = await get_brand_access(brand_id, db, user)
    outcome = await captions.generate(db, provider, brand=brand, user=user, action="rewrite",
                                      prompt=prompts.rewrite_prompt(req.caption, req.style),
                                      platforms=req.platforms, ip=client_ip(request),
                                      post_hashtags=captions.clean_hashtags(req.hashtags), post_cta=req.cta)
    return _response(outcome)


@router.post("/brands/{brand_id}/ai/hashtags", response_model=AIResponse)
async def suggest_hashtags(brand_id: UUID, req: AIHashtagsRequest, request: Request,
                           db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                           provider: AIProvider | None = Depends(get_ai_provider)):
    """Hashtags for a caption (one option holding the list)."""
    brand = await get_brand_access(brand_id, db, user)
    outcome = await captions.generate(db, provider, brand=brand, user=user, action="hashtags",
                                      prompt=prompts.hashtags_prompt(req.caption), platforms=req.platforms,
                                      ip=client_ip(request))
    return _response(outcome)
