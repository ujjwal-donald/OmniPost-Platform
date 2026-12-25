"""Media uploads: tenancy-guarded, magic-byte validated, EXIF-stripped.

The file's EXTENSION and Content-Type header are attacker-controlled; the
actual bytes are validated. Photos are re-encoded to drop EXIF (GPS, device
serials) before anything can reference them. Adding or removing media
changes the post's content, so the content hash is recomputed and any
approval invalidated — the tamper chain stays truthful.

post_id is REQUIRED: an upload always belongs to a post, so no orphan files
accumulate in storage. The frontend creates the draft first, then uploads.
"""
import io
import logging
import os
import uuid as uuid_mod
from typing import Optional
from uuid import UUID

import filetype
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import (
    ALLOWED_IMAGE_EXTENSIONS, ALLOWED_IMAGE_MIMES,
    ALLOWED_VIDEO_EXTENSIONS, ALLOWED_VIDEO_MIMES,
)
from app.core.dependencies import get_current_user, get_post_access
from app.core.rate_limit import workspace_rate_limit
from app.core.security import post_content_hash
from app.db.session import get_db
from app.models import (
    ApprovalAction, ApprovalLog, Brand, MediaType, OperationType,
    Post, PostMedia, PostStatus, UsageLog, User, WorkspaceMember,
)
from app.schemas.schemas import MediaReorderRequest, MediaUploadResponse, MessageResponse
from app.services.features import enforce_limit, require_feature
from app.services.images import PhotoTooLarge, one_at_a_time, open_photo
from app.services.storage import delete_unreferenced_files, display_key, get_storage, stored_keys
from app.services.video_info import video_info

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/media", tags=["Media"], dependencies=[Depends(workspace_rate_limit)])

_MB = 1024 * 1024


def _strip_exif(data: bytes, mime: str) -> bytes:
    """Re-encode an image without metadata. GIFs skipped (animation would
    flatten; GIF carries no EXIF): decided by what the file IS, or a photo named
    .gif would keep the place it was taken. A photo that can't be cleaned is
    refused, never stored as it came.

    Phones store most photos sideways plus an EXIF Orientation tag saying how
    to turn them. Dropping the tag alone left those photos sideways on
    Facebook (2026-12-15), so the pixels are turned upright first. The colour
    profile is kept: it is not personal data, and without it phone colours
    shift. JPEG/WEBP are saved at high quality (Pillow's default 75 visibly
    softened photos)."""
    if mime == "image/gif":
        open_photo(data)           # size check only
        return data
    with one_at_a_time():
        img = open_photo(data)
        # Some phones save MPO: a JPEG with extra pictures inside, which Instagram refuses.
        fmt = "JPEG" if img.format == "MPO" else img.format
        icc_profile = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)  # upright pixels, Orientation tag consumed
        if fmt == "JPEG" and img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        options = {"quality": 95} if fmt in ("JPEG", "WEBP") else {}
        if icc_profile:
            options["icc_profile"] = icc_profile
        clean = io.BytesIO()
        for note in ("comment", "exif", "xmp"):
            img.info.pop(note, None)            # Pillow would carry these over
        img.save(clean, format=fmt, **options)  # no exif kwarg = metadata dropped
        return clean.getvalue()


DISPLAY_MAX_EDGE = 1600  # px: sharp on a big screen, a fraction of a phone photo's size


def _display_copy(data: bytes, ext: str) -> bytes | None:
    """A smaller copy of a photo for the app's screens, or None when the
    photo is already small enough (or a GIF, or unreadable).

    Every list, calendar tile and preview used to download the full photo,
    often 4-8 MB (2026-12-15). Publishing still uses the original. Same
    format as the original, so format checks on the link (LinkedIn and WEBP)
    still see what will be published."""
    if ext == ".gif":
        return None
    try:
        img = open_photo(data)
        if max(img.size) <= DISPLAY_MAX_EDGE:
            return None
        fmt = img.format
        icc_profile = img.info.get("icc_profile")
        with one_at_a_time():
            img.thumbnail((DISPLAY_MAX_EDGE, DISPLAY_MAX_EDGE), Image.Resampling.LANCZOS)
        options = {"quality": 85} if fmt in ("JPEG", "WEBP") else {"optimize": True} if fmt == "PNG" else {}
        if icc_profile:
            options["icc_profile"] = icc_profile
        out = io.BytesIO()
        img.save(out, format=fmt, **options)
        return out.getvalue()
    except Exception as exc:  # noqa: BLE001 — screens fall back to the original
        logger.warning(f"[Media] display copy failed: {exc}")
        return None


def _measure(data: bytes, media_type: MediaType) -> dict:
    """Picture size, and length for a video: platforms have rules for both."""
    if media_type == MediaType.VIDEO:
        return video_info(data)
    try:
        width, height = open_photo(data).size
        return {"width": width, "height": height}
    except Exception:  # noqa: BLE001 — the size checks are skipped then
        return {}


async def read_validated_upload(file: UploadFile, *, images_only: bool = False) -> tuple[bytes, str, str, MediaType]:
    """Shared by post media and brand logos: extension allow-list, chunked
    size cap, magic-byte check, EXIF strip. Returns (bytes, ext, mime, type)."""
    filename = file.filename or "media"
    ext = os.path.splitext(filename)[1].lower()
    if ext in ALLOWED_IMAGE_EXTENSIONS:
        media_type, max_bytes, allowed = MediaType.IMAGE, settings.MAX_IMAGE_SIZE_MB * 1024 * 1024, ALLOWED_IMAGE_MIMES
    elif ext in ALLOWED_VIDEO_EXTENSIONS and not images_only:
        media_type, max_bytes, allowed = MediaType.VIDEO, settings.MAX_VIDEO_SIZE_MB * 1024 * 1024, ALLOWED_VIDEO_MIMES
    else:
        allowed_list = "JPG, PNG, WEBP, GIF" + ("" if images_only else ", MP4, MOV or WEBM")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Unsupported file format. Upload {allowed_list}.")

    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                detail=f"File exceeds the {max_bytes // (1024 * 1024)}MB limit.")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    kind = filetype.guess(data[:8192])
    if kind is None or kind.mime not in allowed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="File content does not match an allowed media type.")
    if media_type == MediaType.IMAGE:
        # Decoding/re-encoding a large photo is CPU work: off the event loop.
        try:
            data = await run_in_threadpool(_strip_exif, data, kind.mime)
        except (PhotoTooLarge, Image.DecompressionBombError):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This photo has too many pixels. The most is about 50 megapixels.") from None
        except Exception as exc:  # noqa: BLE001 — damaged, or not really a photo
            logger.warning("[Media] photo could not be cleaned: %s", type(exc).__name__)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This photo can't be read. Save it again as JPG or PNG and try once more.") from None
    return data, ext, kind.mime, media_type


async def _invalidate_if_approved(post: Post, user: User, db: AsyncSession, reason: str) -> None:
    from app.api.v1.posts import cancel_open_jobs  # local import avoids cycle at module load

    prev_status = post.status
    new_hash = post_content_hash(post)
    if new_hash == post.content_hash:
        return
    post.content_hash = new_hash
    post.version_number += 1
    # Failed too, like a text edit: it could otherwise neither be retried nor resubmitted.
    if prev_status in (PostStatus.APPROVED, PostStatus.SCHEDULED, PostStatus.FAILED):
        post.status = PostStatus.DRAFT
        db.add(ApprovalLog(
            post_id=post.id, user_id=user.id, action=ApprovalAction.INVALIDATED,
            content_hash_at_action=new_hash, rejection_reason=reason,
        ))
        if prev_status == PostStatus.SCHEDULED:
            await cancel_open_jobs(post, db, "Cancelled: " + reason)
            post.scheduled_at = None


@router.post("/upload", response_model=MediaUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_media(
    request: Request,
    file: UploadFile = File(...),
    post_id: UUID = Form(...),
    alt_text: Optional[str] = Form(None, max_length=500),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    filename = file.filename or "media"
    from app.api.v1.posts import assert_editable  # local import avoids cycle at module load

    async def checked_post() -> tuple[Post, UUID]:
        """Lock the post and run every check an upload must pass. Runs twice:
        once before the file goes to storage (to fail fast) and once after,
        because the locks are let go while the file uploads."""
        # TENANT ISOLATION: the target post must be in the caller's workspace.
        post = await get_post_access(post_id, db, user)
        assert_editable(post)
        if len(post.media) >= settings.MAX_MEDIA_PER_POST:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"A post can have at most {settings.MAX_MEDIA_PER_POST} media files.")
        workspace_id = await db.scalar(select(Brand.workspace_id).where(Brand.id == post.brand_id))
        if media_type == MediaType.VIDEO:
            await require_feature(db, workspace_id, "video_uploads")

        async def megabytes_after_upload() -> int:
            # Media the workspace is keeping right now (deleting media frees
            # space) plus this file, rounded up to a whole megabyte.
            stored = await db.scalar(
                select(func.coalesce(func.sum(PostMedia.meta["file_size"].as_integer()), 0))
                .join(Post, Post.id == PostMedia.post_id)
                .join(Brand, Brand.id == Post.brand_id)
                .where(Brand.workspace_id == workspace_id)
            )
            return -(-(int(stored) + len(data)) // _MB)
        await enforce_limit(db, workspace_id, "max_storage_mb", megabytes_after_upload, adding=0,
                            message="This upload would go over your plan's media storage limit.")
        return post, workspace_id

    # May they add to this post at all? Asked before the file is read into memory.
    assert_editable(await get_post_access(post_id, db, user))
    await db.commit()          # no lock and no connection held while the file is read and cleaned
    data, ext, mime, media_type = await read_validated_upload(file)
    await checked_post()
    # Let go of the post and workspace locks before the slow part. Sending a
    # photo to storage can take minutes; holding the locks that long made
    # deleting or editing the post fail (lock wait timeout) and blocked every
    # other upload in the workspace. Nothing has been written yet; commit
    # (not rollback) so loaded objects such as the user stay usable.
    await db.commit()

    name = uuid_mod.uuid4().hex
    storage_key = f"media/{name}{ext}"
    small = await run_in_threadpool(_display_copy, data, ext) if media_type == MediaType.IMAGE else None
    small_key = f"media/{name}-display{ext}" if small else None
    storage = get_storage()
    await run_in_threadpool(storage.save, storage_key, data)  # S3 upload: blocking I/O
    if small:
        try:
            await run_in_threadpool(storage.save, small_key, small)
        except Exception:  # noqa: BLE001 — screens show the original instead
            logger.warning("could not save the display copy of %s", storage_key, exc_info=True)
            small_key = None
    saved_keys = [k for k in (storage_key, small_key) if k]

    meta = {"original_filename": filename, "file_size": len(data), "mime": mime,
            **await run_in_threadpool(_measure, data, media_type)}
    if small_key:
        meta["display_key"] = small_key
    media_id = uuid_mod.uuid4()
    try:
        # Lock again and check again: the post may have been deleted,
        # approved or filled up while the file was uploading.
        post, workspace_id = await checked_post()
        item = PostMedia(
            id=media_id, post_id=post.id, storage_key=storage_key,
            media_type=media_type, alt_text=alt_text,
            sort_order=len(post.media), meta=meta,
        )
        db.add(item)
        await db.flush()
        await db.refresh(post, ["media"])
        await _invalidate_if_approved(post, user, db, "Media added after approval; reset to draft.")

        db.add(UsageLog(workspace_id=workspace_id, user_id=user.id,
                        operation=OperationType.MEDIA_UPLOADED,
                        meta={"post_id": str(post.id), "bytes": len(data)}))
        await db.commit()
    except Exception:
        for key in saved_keys:  # don't leave the files behind if the row failed
            await run_in_threadpool(storage.delete, key)
        raise

    return MediaUploadResponse(
        id=media_id,
        media_url=storage.display_url(display_key(item)),
        media_type=media_type.value,
        metadata={"original_filename": filename, "file_size": len(data), "mime": mime},
    )


@router.patch("/reorder", response_model=MessageResponse)
async def reorder_media(req: MediaReorderRequest, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Set carousel order. The list must contain exactly the post's media
    IDs — no additions, omissions or foreign IDs. The order (and so the
    cover) is part of what was approved: changing it sends an approved post
    back to draft, like any other edit."""
    from app.api.v1.posts import assert_editable  # local import avoids cycle at module load
    post = await get_post_access(req.post_id, db, user)
    assert_editable(post)

    current = {m.id: m for m in post.media}
    if set(req.media_ids) != set(current) or len(req.media_ids) != len(current):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="media_ids must list every media item of this post exactly once.")
    if req.media_ids == [m.id for m in post.media]:
        return MessageResponse(message="Media order updated.")
    for position, media_id in enumerate(req.media_ids):
        current[media_id].sort_order = position
    await _invalidate_if_approved(post, user, db, "Media order changed after approval; reset to draft.")
    await db.commit()
    return MessageResponse(message="Media order updated.")


@router.delete("/{media_id}", response_model=MessageResponse)
async def delete_media(media_id: UUID, db: AsyncSession = Depends(get_db),
                       user: User = Depends(get_current_user)):
    # TENANT ISOLATION: only members of the owning workspace.
    item = await db.scalar(
        select(PostMedia)
        .join(Post, Post.id == PostMedia.post_id)
        .join(Brand, Brand.id == Post.brand_id)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Brand.workspace_id)
        .where(PostMedia.id == media_id, WorkspaceMember.user_id == user.id)
    )
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media not found.")

    from app.api.v1.posts import assert_editable  # local import avoids cycle at module load
    post = await get_post_access(item.post_id, db, user)
    assert_editable(post)

    file_keys = stored_keys(item)
    await db.delete(item)
    await db.flush()
    await db.refresh(post, ["media"])
    await _invalidate_if_approved(post, user, db, "Media removed after approval; reset to draft.")
    await db.commit()
    await delete_unreferenced_files(db, file_keys)  # after the commit (DB-18)
    return MessageResponse(message="Media deleted.")
