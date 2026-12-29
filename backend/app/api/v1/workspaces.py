from datetime import datetime, timedelta, timezone
from typing import List
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.core.dependencies import client_ip, get_current_user, get_workspace_member, require_role
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.core.features import FEATURES
from app.models import (
    ApprovalLink, AuditAction, OperationType, Plan, UsageLog, User, Workspace, WorkspaceMember, WorkspaceRole,
)
from app.schemas.schemas import (
    AddMemberRequest, MemberResponse, MemberRoleUpdate, MessageResponse, UsageSummaryResponse,
    WorkspaceCreate, WorkspaceFeature, WorkspaceFeaturesResponse, WorkspaceResponse, WorkspaceUpdate,
)
from app.services import approval_deadlines as deadlines
from app.services import approvals as reviewers
from app.services.approval_links import describe_minutes, expiry_bounds
from app.services.audit import record_audit_event
from app.services import accounts
from app.services.features import require_feature, resolve_features
from app.services.platform_settings import get_setting
from app.services.storage import get_storage

MAX_OWNED_WORKSPACES = 10
router = APIRouter(prefix="/workspaces", tags=["Workspaces"], dependencies=[Depends(workspace_rate_limit)])


@router.get("", response_model=List[WorkspaceResponse])
async def list_my_workspaces(db: AsyncSession = Depends(get_db),
                             user: User = Depends(get_current_user)):
    result = await db.execute(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(Workspace.created_at.desc())
    )
    return [WorkspaceResponse.model_validate(w) for w in result.scalars().all()]


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
async def create_workspace(req: WorkspaceCreate, request: Request,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    # Every workspace starts with its own free allowance, so they can't be endless.
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())
    if await db.scalar(select(func.count(Workspace.id)).where(Workspace.owner_id == user.id)) >= MAX_OWNED_WORKSPACES:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            f"One person can own at most {MAX_OWNED_WORKSPACES} workspaces. Contact support if you need more.")
    workspace = await accounts.create_workspace(db, owner_id=user.id, name=req.name)
    record_audit_event(
        db, action=AuditAction.CREATE, entity_type="Workspace", entity_id=workspace.id,
        workspace_id=workspace.id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"name": workspace.name}}, ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(workspace)
    return WorkspaceResponse.model_validate(workspace)


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
async def get_workspace(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    await get_workspace_member(workspace_id, db, user)
    workspace = await db.scalar(select(Workspace).where(Workspace.id == workspace_id))
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")
    return WorkspaceResponse.model_validate(workspace)


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
async def update_workspace(workspace_id: UUID, req: WorkspaceUpdate, request: Request,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)

    workspace = await db.scalar(select(Workspace).where(Workspace.id == workspace_id))
    if not workspace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")

    before: dict = {}
    after: dict = {}
    if req.name:
        before["name"], workspace.name = workspace.name, req.name.strip()
        after["name"] = workspace.name
    if req.allow_self_approval is not None:
        # Governance switch — owner only (an admin must not relax the rule for themselves).
        require_role(member, WorkspaceRole.OWNER)
        # Requiring a second person to approve is the plan's approval
        # workflow. Switching the rule OFF is always allowed.
        if not req.allow_self_approval and workspace.allow_self_approval:
            await require_feature(db, workspace_id, "approval_workflow")
        before["allow_self_approval"] = workspace.allow_self_approval
        workspace.allow_self_approval = req.allow_self_approval
        after["allow_self_approval"] = workspace.allow_self_approval
    if req.approval_link_default_minutes is not None:
        # D5: the agency default must sit inside the platform range. 0 = follow
        # the platform default again.
        minutes = req.approval_link_default_minutes or None
        if minutes is not None:
            bounds = await expiry_bounds(db)
            if not bounds.minimum <= minutes <= bounds.maximum:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Choose between {describe_minutes(bounds.minimum)} and "
                           f"{describe_minutes(bounds.maximum)}.",
                )
        before["approval_link_default_minutes"] = workspace.approval_link_default_minutes
        workspace.approval_link_default_minutes = minutes
        after["approval_link_default_minutes"] = minutes
    if req.approval_due_default_hours is not None:
        # Default approval deadline, inside the platform range. 0 = platform default.
        hours = req.approval_due_default_hours or None
        if hours is not None:
            await require_feature(db, workspace_id, "approval_reminders")
            deadlines.check_hours_in_range(await deadlines.due_bounds(db), hours)
        before["approval_due_default_hours"] = workspace.approval_due_default_hours
        workspace.approval_due_default_hours = hours
        after["approval_due_default_hours"] = hours
    if req.certificate_verification_enabled is not None:
        # Who may check this agency's certificates is the owner's call.
        require_role(member, WorkspaceRole.OWNER)
        before["certificate_verification_enabled"] = workspace.certificate_verification_enabled
        workspace.certificate_verification_enabled = req.certificate_verification_enabled
        after["certificate_verification_enabled"] = req.certificate_verification_enabled
    if req.email_client_reminders is not None:
        # Writing to an agency's clients is the agency's decision, and only
        # possible when this server can send email and the plan includes it.
        if req.email_client_reminders:
            if not settings.email_enabled:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail="Email isn't set up on this server yet, so reminders can't be emailed.")
            await require_feature(db, workspace_id, "email_notifications")
        before["email_client_reminders"] = workspace.email_client_reminders
        workspace.email_client_reminders = req.email_client_reminders
        after["email_client_reminders"] = req.email_client_reminders
    if req.ai_writing_enabled is not None:
        # Whether the workspace's brand profiles and briefs go to the AI
        # provider at all is the owner's call (plan §4.4).
        require_role(member, WorkspaceRole.OWNER)
        before["ai_writing_enabled"] = workspace.ai_writing_enabled
        workspace.ai_writing_enabled = req.ai_writing_enabled
        after["ai_writing_enabled"] = req.ai_writing_enabled
    if after:
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="Workspace", entity_id=workspace.id,
            workspace_id=workspace.id, user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"before": before, "after": after}, ip_address=client_ip(request),
        )
    await db.commit()
    await db.refresh(workspace)
    return WorkspaceResponse.model_validate(workspace)


async def _replace_logo(db, workspace: Workspace, new_key: str | None, user: User, request: Request) -> None:
    """Point the workspace at another logo file (or none), then delete the old one."""
    old_key, workspace.logo_storage_key = workspace.logo_storage_key, new_key
    record_audit_event(
        db, action=AuditAction.UPDATE, entity_type="Workspace", entity_id=workspace.id,
        workspace_id=workspace.id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"before": {"logo_file": old_key}, "after": {"logo_file": new_key}}, ip_address=client_ip(request),
    )
    await db.commit()
    if old_key:
        await run_in_threadpool(get_storage().delete, old_key)
    await db.refresh(workspace)


@router.post("/{workspace_id}/logo", response_model=WorkspaceResponse)
async def upload_workspace_logo(workspace_id: UUID, request: Request, file: UploadFile = File(...),
                                db: AsyncSession = Depends(get_db),
                                user: User = Depends(get_current_user)):
    """The agency's logo for client reports. Same checks as post photos."""
    from app.api.v1.media import read_validated_upload  # local import avoids cycle at module load
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    data, ext, _mime, _type = await read_validated_upload(file, images_only=True)
    key = f"workspaces/{workspace_id}/logo-{uuid4().hex}{ext}"
    await run_in_threadpool(get_storage().save, key, data)
    # Locked, so two uploads at once can't leave a file nobody points at.
    workspace = await db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
    await _replace_logo(db, workspace, key, user, request)
    return WorkspaceResponse.model_validate(workspace)


@router.delete("/{workspace_id}/logo", response_model=WorkspaceResponse)
async def remove_workspace_logo(workspace_id: UUID, request: Request,
                                db: AsyncSession = Depends(get_db),
                                user: User = Depends(get_current_user)):
    member = await get_workspace_member(workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    workspace = await db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
    if workspace.logo_storage_key:
        await _replace_logo(db, workspace, None, user, request)
    return WorkspaceResponse.model_validate(workspace)


@router.get("/{workspace_id}/usage", response_model=UsageSummaryResponse)
async def usage_summary(workspace_id: UUID, days: int = Query(30, ge=1, le=365),
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Operation counts for the last N days — the seed of the Phase 3 credit
    system. ai_generation is reserved and always 0 in Phase 1."""
    await get_workspace_member(workspace_id, db, user)
    since = datetime.now(timezone.utc) - timedelta(days=days)

    rows = await db.execute(
        select(UsageLog.operation, func.count(UsageLog.id))
        .where(UsageLog.workspace_id == workspace_id, UsageLog.created_at >= since)
        .group_by(UsageLog.operation)
    )
    counts = {op.value: 0 for op in OperationType}
    for operation, n in rows.all():
        counts[operation.value] = n

    media_bytes = await db.scalar(
        select(func.coalesce(func.sum((UsageLog.meta["bytes"]).as_integer()), 0))
        .where(UsageLog.workspace_id == workspace_id, UsageLog.created_at >= since,
               UsageLog.operation == OperationType.MEDIA_UPLOADED)
    )
    return UsageSummaryResponse(
        workspace_id=workspace_id, days=days, counts=counts,
        media_bytes=int(media_bytes or 0), ai_generations=counts[OperationType.AI_GENERATION.value],
    )


@router.get("/{workspace_id}/features", response_model=WorkspaceFeaturesResponse)
async def workspace_features(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                             user: User = Depends(get_current_user)):
    """What this workspace's plan allows, for the web app to hide or lock
    what is not included. Display only — every route enforces it itself."""
    await get_workspace_member(workspace_id, db, user)
    plan = await db.scalar(
        select(Plan).join(Workspace, Workspace.plan_id == Plan.id).where(Workspace.id == workspace_id)
    )
    resolved = await resolve_features(db, workspace_id)
    return WorkspaceFeaturesResponse(
        workspace_id=workspace_id, plan_key=plan.key, plan_name=plan.name,
        features=[
            WorkspaceFeature(
                key=f.key, name=f.name, category=f.category, value_type=f.value_type.value,
                enabled=resolved[f.key].enabled, limit=resolved[f.key].limit,
            )
            for f in FEATURES
        ],
    )


@router.get("/{workspace_id}/members", response_model=List[MemberResponse])
async def list_members(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    await get_workspace_member(workspace_id, db, user)
    result = await db.execute(
        select(WorkspaceMember)
        .options(selectinload(WorkspaceMember.user))
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.joined_at.asc())
    )
    return [
        MemberResponse(
            id=m.id, user_id=m.user_id, role=m.role.value, joined_at=m.joined_at,
            email=m.user.email, full_name=m.user.full_name, avatar_url=m.user.avatar_url,
        )
        for m in result.scalars().all()
    ]


@router.post("/{workspace_id}/members", response_model=MessageResponse)
async def add_member(workspace_id: UUID, req: AddMemberRequest, request: Request,
                     db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    caller = await get_workspace_member(workspace_id, db, user)
    require_role(caller, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)

    # Replaced by invitations; staff switch it off once invitation emails work.
    if not await get_setting(db, "allow_direct_member_add"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Send an invitation instead: people join your team by accepting it.")

    # ── Privilege escalation guards ────────────────────────────────────
    # OWNER is never granted here: ownership transfer is its own flow.
    if req.role == WorkspaceRole.OWNER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The owner role cannot be assigned here.",
        )
    # Only the owner can grant ADMIN; admins may add members only.
    if req.role == WorkspaceRole.ADMIN and caller.role != WorkspaceRole.OWNER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the workspace owner can grant the admin role.",
        )

    target = await db.scalar(select(User).where(User.email == req.email.lower()))
    if not target:
        # Neutral wording — never confirm whether an email has an account.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This user could not be added. Check the email address or ask them to sign up first.",
        )

    existing = await db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == target.id,
        )
    )
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="User is already a member of this workspace.")

    # Plan limit, row lock and the "second member" rule live in the shared
    # account rules, so the admin panel adds members exactly the same way.
    review_switched_on = await accounts.add_member(
        db, workspace_id=workspace_id, user_id=target.id, role=req.role,
        enable_review_on_second_member=True,
    )
    record_audit_event(
        db, action=AuditAction.INVITE, entity_type="WorkspaceMember", entity_id=target.id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"member_email": target.email, "role": req.role.value}},
        ip_address=client_ip(request),
    )

    # Self-approval exists so a one-person business can finish the journey
    # alone. The moment a second person joins there is someone else to
    # approve, so author != approver is switched on — once, on the 1 -> 2
    # transition only. If the owner later re-enables it deliberately, later
    # invites leave that choice alone.
    message = f"Added {target.full_name} to the workspace."
    if review_switched_on:
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="Workspace", entity_id=workspace_id,
            workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"before": {"allow_self_approval": True}, "after": {"allow_self_approval": False},
                     "reason": "automatic: second member joined"},
            ip_address=client_ip(request),
        )
        message += (" Posts now need approval from someone other than their author;"
                    " the owner can change this in workspace settings.")
    await db.commit()
    return MessageResponse(message=message)


async def _member_for_owner(db: AsyncSession, workspace_id: UUID, member_user_id: UUID,
                            user: User) -> tuple[WorkspaceMember, User]:
    """The team member the owner wants to change, locked. Owner only, and never
    the owner themselves: a workspace always has exactly one, and the owner role
    moves only by an ownership transfer."""
    caller = await get_workspace_member(workspace_id, db, user)
    if caller.role != WorkspaceRole.OWNER:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Only the workspace owner can change roles or remove people.")
    member = await db.scalar(
        select(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == member_user_id)
        .with_for_update()
    )
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't in this workspace.")
    if member.role == WorkspaceRole.OWNER:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "The owner can't be changed or removed here. Ask our support team to transfer ownership first.")
    return member, await db.get(User, member_user_id)


@router.patch("/{workspace_id}/members/{member_user_id}", response_model=MessageResponse)
async def change_member_role(workspace_id: UUID, member_user_id: UUID, req: MemberRoleUpdate, request: Request,
                             db: AsyncSession = Depends(get_db),
                             user: User = Depends(get_current_user)):
    """The owner makes a member a manager, or a manager a member."""
    member, person = await _member_for_owner(db, workspace_id, member_user_id, user)
    if req.role == WorkspaceRole.OWNER:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The owner role cannot be assigned here.")
    label = "a manager" if req.role == WorkspaceRole.ADMIN else "a member"
    if member.role == req.role:
        return MessageResponse(message=f"{person.full_name} is already {label}.")
    before, member.role = member.role, req.role
    released = links = 0
    if req.role == WorkspaceRole.MEMBER:
        # Client links are for owners and managers: the ones they still hold end here.
        links = await _open_links(db, workspace_id, member_user_id)
        released = await reviewers.release_manager_assignments(
            db, workspace_id=workspace_id, user_id=member_user_id, reason="no longer a manager in this workspace")
    record_audit_event(
        db, action=AuditAction.ROLE_CHANGE, entity_type="WorkspaceMember", entity_id=member_user_id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"before": {"role": before.value}, "after": {"role": req.role.value, "member_email": person.email}},
        ip_address=client_ip(request),
    )
    await db.commit()
    return MessageResponse(message=f"{person.full_name} is now {label}." + _moved(released) + _links_ended(links))


@router.delete("/{workspace_id}/members/{member_user_id}", response_model=MessageResponse)
async def remove_member(workspace_id: UUID, member_user_id: UUID, request: Request,
                        db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """The owner takes someone out of the team. Their login and the posts they
    wrote stay; access ends with their next request (membership is read every time)."""
    member, person = await _member_for_owner(db, workspace_id, member_user_id, user)
    # An unused invitation must not let them back in.
    await accounts.void_invitations(db, workspace_id=workspace_id, user_id=member_user_id)
    released = await reviewers.release_manager_assignments(
        db, workspace_id=workspace_id, user_id=member_user_id, reason="no longer in this workspace")
    links = await _open_links(db, workspace_id, member_user_id)
    await db.execute(delete(WorkspaceMember).where(WorkspaceMember.id == member.id))
    record_audit_event(
        db, action=AuditAction.DELETE, entity_type="WorkspaceMember", entity_id=member_user_id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"before": {"role": member.role.value, "member_email": person.email}},
        ip_address=client_ip(request),
    )
    await db.commit()
    return MessageResponse(message=f"{person.full_name} was removed from the team." + _moved(released) + _links_ended(links))


async def _open_links(db: AsyncSession, workspace_id: UUID, user_id: UUID) -> int:
    """Client links this person sent that still wait for an answer."""
    return await db.scalar(select(func.count(ApprovalLink.id)).where(
        ApprovalLink.workspace_id == workspace_id, ApprovalLink.created_by == user_id,
        ApprovalLink.decided_at.is_(None), ApprovalLink.revoked_at.is_(None), ApprovalLink.expires_at > func.now()))


def _links_ended(count: int) -> str:
    if not count:
        return ""
    return (f" {count} client {'link' if count == 1 else 'links'} they sent stopped working: "
            "share those posts with the client again.")


def _moved(count: int) -> str:
    if not count:
        return ""
    return f" {count} {'post' if count == 1 else 'posts'} waiting for them can now be approved by any manager."
