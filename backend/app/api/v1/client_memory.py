"""Client memory: a brand's rules and the changes its client asked for.

For the team only: nothing here is read by the client's page, the
certificate, the report or the staff console. The activity log says who
changed a rule and when, never its text, because platform staff read that log.

Plan: docs/client_memory_plan.md.
"""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import (
    APPROVER_ROLES, client_ip, get_brand_access, get_current_user, get_workspace_member,
)
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import AuditAction, Brand, ChangeRequestText, ClientRule, User, WorkspaceMember
from app.schemas.memory import (
    ClientCommentListResponse, ClientMemoryResponse, ClientRuleCreate, ClientRuleResponse, ClientRuleUpdate,
)
from app.schemas.schemas import MessageResponse
from app.services import client_memory as memory
from app.services.audit import record_audit_event
from app.services.features import require_feature

router = APIRouter(prefix="/brands/{brand_id}/memory", tags=["Client memory"],
                   dependencies=[Depends(workspace_rate_limit)])


async def _access(brand_id: UUID, db: AsyncSession, user: User) -> tuple[Brand, WorkspaceMember]:
    brand = await get_brand_access(brand_id, db, user)
    member = await get_workspace_member(brand.workspace_id, db, user)
    await require_feature(db, brand.workspace_id, memory.FEATURE)
    return brand, member


def _rule_schema(rule: ClientRule, saved_by: str | None, member: WorkspaceMember) -> ClientRuleResponse:
    return ClientRuleResponse(
        id=rule.id, rule=rule.rule, asked_by_name=rule.asked_by_name, asked_on=rule.asked_on,
        source_log_id=rule.source_log_id, source_words=rule.source_words, created_by_name=saved_by,
        created_at=rule.created_at, can_edit=_can_edit(rule, member),
    )


def _can_edit(rule: ClientRule, member: WorkspaceMember) -> bool:
    return rule.created_by == member.user_id or member.role in APPROVER_ROLES


def _audit(db, request: Request, user: User, brand: Brand, action: AuditAction, entity: str, entity_id: UUID,
           changes: dict | None = None) -> None:
    record_audit_event(
        db, action=action, entity_type=entity, entity_id=entity_id, workspace_id=brand.workspace_id,
        user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"brand_id": str(brand.id), **(changes or {})}}, ip_address=client_ip(request),
    )


@router.get("", response_model=ClientMemoryResponse)
async def get_memory(brand_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """What Post Studio shows beside the caption."""
    brand, member = await _access(brand_id, db, user)
    return ClientMemoryResponse(
        rules=[_rule_schema(r, name, member) for r, name in await memory.rules(db, brand.id)],
        max_rules=memory.MAX_RULES, comments=await memory.recent_comments(db, brand.id),
        comments_total=await memory.count_comments(db, brand.id), can_hide=member.role in APPROVER_ROLES,
    )


@router.get("/comments", response_model=ClientCommentListResponse)
async def list_comments(brand_id: UUID, q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1, le=10_000),
                        limit: int = Query(20, ge=1, le=100),
                        db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    brand, _member = await _access(brand_id, db, user)
    search = (q or "").strip() or None
    return ClientCommentListResponse(
        items=await memory.comments(db, brand.id, limit=limit, offset=(page - 1) * limit, search=search),
        total=await memory.count_comments(db, brand.id, search), page=page, limit=limit,
    )


@router.post("/comments/{log_id}/hide", response_model=MessageResponse)
async def hide_comment(brand_id: UUID, log_id: UUID, request: Request,
                       db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Take a comment out of the memory (a phone number in it, say), and its
    words out of any rule made from it. The approval record keeps it."""
    brand, member = await _access(brand_id, db, user)
    if member.role not in APPROVER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners and managers can hide a comment.")
    await _lock(db, brand)   # no rule is being made from it at this moment
    if await memory.comment(db, brand.id, log_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Comment not found.")
    hidden = {"hidden_at": datetime.now(timezone.utc), "hidden_by": user.id}
    await db.execute(pg_insert(ChangeRequestText).values(approval_log_id=log_id, **hidden)
                     .on_conflict_do_update(index_elements=[ChangeRequestText.approval_log_id], set_=hidden))
    await db.execute(update(ClientRule).where(ClientRule.brand_id == brand.id, ClientRule.source_log_id == log_id)
                     .values(source_words=None))
    _audit(db, request, user, brand, AuditAction.UPDATE, "ClientComment", log_id, {"hidden": True})
    await db.commit()
    return MessageResponse(message="Comment hidden. The post's approval record still has it.")


# ── Rules ──────────────────────────────────────────────────────────────
async def _refuse_same_rule(db: AsyncSession, brand: Brand, text: str, ignore: UUID | None = None) -> None:
    same = select(ClientRule.id).where(ClientRule.brand_id == brand.id, func.lower(ClientRule.rule) == func.lower(text))
    if ignore is not None:
        same = same.where(ClientRule.id != ignore)
    if await db.scalar(same.limit(1)):
        raise HTTPException(status.HTTP_409_CONFLICT, "This rule is already saved.")


async def _lock(db: AsyncSession, brand: Brand) -> None:
    """One change to a brand's rules at a time, so the checks below hold."""
    await db.execute(select(Brand.id).where(Brand.id == brand.id).with_for_update(key_share=True))


@router.post("/rules", response_model=ClientRuleResponse, status_code=status.HTTP_201_CREATED)
async def add_rule(brand_id: UUID, req: ClientRuleCreate, request: Request,
                   db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    brand, member = await _access(brand_id, db, user)
    if not brand.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This brand is deactivated.")
    await _lock(db, brand)
    if (await db.scalar(select(func.count(ClientRule.id)).where(ClientRule.brand_id == brand.id))) >= memory.MAX_RULES:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"This brand has {memory.MAX_RULES} rules, the most it can have. Remove one first.")
    await _refuse_same_rule(db, brand, req.rule)
    rule = ClientRule(workspace_id=brand.workspace_id, brand_id=brand.id, rule=req.rule,
                      asked_by_name=req.asked_by_name, asked_on=req.asked_on, created_by=user.id)
    if req.source_log_id is not None:
        found = await memory.comment(db, brand.id, req.source_log_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Comment not found.")
        log, said_by = found
        rule.source_log_id, rule.source_words = log.id, log.rejection_reason
        rule.asked_by_name = (said_by or "")[:120] or None
        rule.asked_on = req.asked_on or log.created_at.date()
    db.add(rule)
    await db.flush()
    _audit(db, request, user, brand, AuditAction.CREATE, "ClientRule", rule.id,
           {"from_comment": req.source_log_id is not None})
    await db.commit()
    await db.refresh(rule)
    return _rule_schema(rule, user.full_name, member)


async def _editable_rule(brand: Brand, member: WorkspaceMember, rule_id: UUID, db: AsyncSession) -> ClientRule:
    rule = await db.scalar(select(ClientRule).where(ClientRule.id == rule_id, ClientRule.brand_id == brand.id)
                           .with_for_update())
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Rule not found.")
    if not _can_edit(rule, member):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Only the person who added this rule, a manager or the owner can change it.")
    return rule


@router.patch("/rules/{rule_id}", response_model=ClientRuleResponse)
async def change_rule(brand_id: UUID, rule_id: UUID, req: ClientRuleUpdate, request: Request,
                      db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    brand, member = await _access(brand_id, db, user)
    await _lock(db, brand)
    rule = await _editable_rule(brand, member, rule_id, db)
    changes = req.model_dump(exclude_unset=True)
    if "rule" in changes:
        await _refuse_same_rule(db, brand, changes["rule"], ignore=rule.id)
    for field, value in changes.items():
        setattr(rule, field, value)
    rule.updated_by = user.id
    _audit(db, request, user, brand, AuditAction.UPDATE, "ClientRule", rule.id, {"changed": sorted(changes)})
    await db.commit()
    await db.refresh(rule)
    return _rule_schema(rule, await db.scalar(select(User.full_name).where(User.id == rule.created_by)), member)


@router.delete("/rules/{rule_id}", response_model=MessageResponse)
async def remove_rule(brand_id: UUID, rule_id: UUID, request: Request,
                      db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    brand, member = await _access(brand_id, db, user)
    rule = await _editable_rule(brand, member, rule_id, db)
    _audit(db, request, user, brand, AuditAction.DELETE, "ClientRule", rule.id)
    await db.delete(rule)
    await db.commit()
    return MessageResponse(message="Rule removed.")
