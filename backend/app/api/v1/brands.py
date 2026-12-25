from typing import List
from uuid import UUID

import uuid as uuid_mod

from fastapi import APIRouter, Depends, File, Request, UploadFile, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.dependencies import (
    client_ip, get_brand_access, get_current_user, get_workspace_member, require_role,
)
from app.core.rate_limit import workspace_rate_limit
from app.db.session import get_db
from app.models import ApprovalLink, AuditAction, Brand, Post, PostStatus, User, WorkspaceRole
from app.schemas.schemas import BrandCreate, BrandLogoResponse, BrandResponse, BrandUpdate, MessageResponse
from app.services.audit import record_audit_event
from app.services import approval_deadlines as deadlines
from app.services.features import enforce_limit, require_feature
from app.services.storage import brand_logo_url, get_storage

router = APIRouter(tags=["Brands"], dependencies=[Depends(workspace_rate_limit)])


def brand_response(brand: Brand) -> BrandResponse:
    """A brand as the API returns it, with a working logo link."""
    out = BrandResponse.model_validate(brand)
    out.logo_url = brand_logo_url(brand)
    return out


@router.get("/workspaces/{workspace_id}/brands", response_model=List[BrandResponse])
async def list_brands(workspace_id: UUID, db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)):
    await get_workspace_member(workspace_id, db, user)
    result = await db.execute(
        select(Brand)
        .where(Brand.workspace_id == workspace_id, Brand.is_active == True)  # noqa: E712
        .order_by(Brand.created_at.desc())
    )
    return [brand_response(b) for b in result.scalars().all()]


@router.post("/workspaces/{workspace_id}/brands", response_model=BrandResponse,
             status_code=status.HTTP_201_CREATED)
async def create_brand(workspace_id: UUID, req: BrandCreate, request: Request,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    await get_workspace_member(workspace_id, db, user)  # any member can create brands

    async def active_brands() -> int:
        return await db.scalar(
            select(func.count(Brand.id)).where(Brand.workspace_id == workspace_id, Brand.is_active == True)  # noqa: E712
        )
    await enforce_limit(db, workspace_id, "max_brands", active_brands)

    brand = Brand(
        workspace_id=workspace_id,
        name=req.name.strip(),
        industry=req.industry,
        target_audience=req.target_audience,
        tone_of_voice=req.tone_of_voice,
        language=req.language or "en",
        logo_url=req.logo_url,
        brand_guidelines=req.brand_guidelines or {},
        is_active=True,
    )
    db.add(brand)
    await db.flush()
    record_audit_event(
        db, action=AuditAction.CREATE, entity_type="Brand", entity_id=brand.id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"name": brand.name}}, ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(brand)
    return brand_response(brand)


@router.get("/brands/{brand_id}", response_model=BrandResponse)
async def get_brand(brand_id: UUID, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    brand = await get_brand_access(brand_id, db, user)
    return brand_response(brand)


@router.patch("/brands/{brand_id}", response_model=BrandResponse)
async def update_brand(brand_id: UUID, req: BrandUpdate, request: Request,
                       db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    brand = await get_brand_access(brand_id, db, user)

    changed = req.model_dump(exclude_unset=True)
    approval_rules = {"approval_due_hours", "approval_escalate_after_hours", "approval_release_when_overdue"}
    if approval_rules & changed.keys():
        # Who reviews and how fast is governance: owners and managers only.
        member = await get_workspace_member(brand.workspace_id, db, user)
        require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
        await require_feature(db, brand.workspace_id, "approval_reminders")
        for key in ("approval_due_hours", "approval_escalate_after_hours"):
            if key in changed:
                changed[key] = changed[key] or None      # 0 = follow the workspace default
        if changed.get("approval_due_hours"):
            deadlines.check_hours_in_range(await deadlines.due_bounds(db), changed["approval_due_hours"])
    if "brand_guidelines" in changed:
        # The client's keys replace the client's keys; the server's own
        # "_" keys (the logo's storage key) are kept, never dropped.
        internal = {k: v for k, v in (brand.brand_guidelines or {}).items() if k.startswith("_")}
        changed["brand_guidelines"] = {**changed["brand_guidelines"], **internal}
    # A logo link typed in (or the logo removed) replaces an uploaded logo:
    # forget its stored file, and delete it once the change is saved.
    dropped_logo = None
    if "logo_url" in changed:
        guidelines = changed.get("brand_guidelines", brand.brand_guidelines) or {}
        dropped_logo = guidelines.get("_logo_storage_key")
        if dropped_logo:
            changed["brand_guidelines"] = {k: v for k, v in guidelines.items() if k != "_logo_storage_key"}
            if not str(dropped_logo).startswith(f"brands/{brand.id}/"):
                dropped_logo = None  # defence in depth: only ever delete this brand's own logo files
    before = {k: getattr(brand, k) for k in changed}
    for field, value in changed.items():
        setattr(brand, field, value)

    if changed:
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="Brand", entity_id=brand.id,
            workspace_id=brand.workspace_id, user_id=user.id, user_email=user.email,
            user_name=user.full_name, changes={"before": before, "after": changed},
            ip_address=client_ip(request),
        )
    await db.commit()
    if dropped_logo:
        await run_in_threadpool(get_storage().delete, dropped_logo)
    await db.refresh(brand)
    return brand_response(brand)


@router.post("/brands/{brand_id}/logo", response_model=BrandLogoResponse)
async def upload_brand_logo(brand_id: UUID, request: Request, file: UploadFile = File(...),
                            db: AsyncSession = Depends(get_db),
                            user: User = Depends(get_current_user)):
    """Images only, same validation pipeline as post media. Replaces the
    previous logo file."""
    from app.api.v1.media import read_validated_upload  # local import avoids cycle at module load
    brand = await get_brand_access(brand_id, db, user)

    data, ext, _mime, _type = await read_validated_upload(file, images_only=True)
    storage_key = f"brands/{brand.id}/logo-{uuid_mod.uuid4().hex}{ext}"
    storage = get_storage()
    await run_in_threadpool(storage.save, storage_key, data)

    old_key = (brand.brand_guidelines or {}).get("_logo_storage_key")
    if old_key and not str(old_key).startswith(f"brands/{brand.id}/"):
        old_key = None  # defence in depth: only ever delete this brand's own logo files
    # The link is made each time the logo is shown (brand_logo_url): a
    # signed link saved here would stop working within the hour.
    brand.logo_url = None
    brand.brand_guidelines = {**(brand.brand_guidelines or {}), "_logo_storage_key": storage_key}
    record_audit_event(
        db, action=AuditAction.UPDATE, entity_type="Brand", entity_id=brand.id,
        workspace_id=brand.workspace_id, user_id=user.id, user_email=user.email,
        user_name=user.full_name, changes={"after": {"logo_file": storage_key}},
        ip_address=client_ip(request),
    )
    await db.commit()
    if old_key:
        await run_in_threadpool(storage.delete, old_key)
    return BrandLogoResponse(brand_id=brand.id, logo_url=brand_logo_url(brand))


@router.delete("/brands/{brand_id}", response_model=MessageResponse)
async def deactivate_brand(brand_id: UUID, request: Request,
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    brand = await get_brand_access(brand_id, db, user)
    # Deactivation removes a client's whole content library from view —
    # restricted to admin/owner.
    member = await get_workspace_member(brand.workspace_id, db, user)
    require_role(member, WorkspaceRole.OWNER, WorkspaceRole.ADMIN)

    brand.is_active = False
    # Nothing more goes to this client: scheduled posts go back to "approved".
    from app.api.v1.posts import cancel_open_jobs  # local import avoids cycle at module load

    for post in (await db.scalars(select(Post).where(Post.brand_id == brand.id, Post.status == PostStatus.SCHEDULED)
                                  .with_for_update())).all():
        await cancel_open_jobs(post, db, "The brand was removed.")
        post.status, post.scheduled_at = PostStatus.APPROVED, None
    # D13: a deactivated brand's client links stop working at once.
    revoked = (await db.execute(
        update(ApprovalLink)
        .where(ApprovalLink.post_id.in_(select(Post.id).where(Post.brand_id == brand.id)),
               ApprovalLink.decided_at.is_(None), ApprovalLink.revoked_at.is_(None))
        .values(revoked_at=func.now(), revoke_reason="brand_deactivated")
        .execution_options(synchronize_session=False)
    )).rowcount
    record_audit_event(
        db, action=AuditAction.DELETE, entity_type="Brand", entity_id=brand.id,
        workspace_id=brand.workspace_id, user_id=user.id, user_email=user.email,
        user_name=user.full_name, changes={"before": {"is_active": True},
                                           "after": {"client_links_revoked": revoked}},
        ip_address=client_ip(request),
    )
    await db.commit()
    return MessageResponse(message="Brand deactivated.")
