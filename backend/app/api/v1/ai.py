"""AI caption writing: Write with AI, Rewrite, Suggest hashtags.

Every route is scoped to a brand the caller can reach (404 otherwise), so a
draft that isn't saved yet can still use it. The result goes into the editor
as a draft; saving it into a post with `ai_generation_ids` marks the post
AI-assisted. Nothing here publishes or approves anything.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import client_ip, get_brand_access, get_current_user, get_workspace_member
from app.db.session import get_db
from app.models import User
from app.schemas.ai import AIAllowance, AIHashtagsRequest, AIOption, AIResponse, AIRewriteRequest, AIWriteRequest
from app.services.ai import captions, prompts
from app.services.ai.provider import AIProvider, get_ai_provider

router = APIRouter(tags=["AI writing"])


def _response(outcome: captions.Outcome) -> AIResponse:
    return AIResponse(
        generation_id=outcome.generation_id, model=outcome.model,
        options=[AIOption(caption=o.caption, hashtags=o.hashtags, cta=o.cta, problems=o.problems)
                 for o in outcome.options],
    )


@router.get("/workspaces/{workspace_id}/ai/allowance", response_model=AIAllowance)
async def ai_allowance(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    """Whether AI writing can be used in this workspace now, and how much of
    the month's allowance is used. Any member may ask."""
    await get_workspace_member(workspace_id, db, user)
    return AIAllowance(**await captions.allowance(db, workspace_id))


@router.post("/brands/{brand_id}/ai/captions", response_model=AIResponse)
async def write_captions(brand_id: UUID, req: AIWriteRequest, request: Request,
                         db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user),
                         provider: AIProvider | None = Depends(get_ai_provider)):
    """Three post options (caption, hashtags, call to action) from a short brief."""
    brand = await get_brand_access(brand_id, db, user)
    outcome = await captions.generate(db, provider, brand=brand, user=user, action="write",
                                      prompt=prompts.write_prompt(req.brief), platforms=req.platforms,
                                      ip=client_ip(request))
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
