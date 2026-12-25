"""Photos for the AI writer: a post's own photos, read on the server.

The browser sends only media ids. Each id must be a photo on a post of the
same brand (otherwise 404, as if it did not exist), so nobody can have the
AI look at another workspace's pictures. The file is read from storage, so
this works with local storage too (no public link needed), and is shrunk to
AI_IMAGE_MAX_EDGE before it is sent: enough to read a sign or a price board,
at about a third of the tokens of a full photo. The bytes sent are a fresh
re-encode of an already EXIF-stripped upload: no metadata goes out.
"""
import base64
import io
import logging
import math
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, status
from PIL import Image

from app.services.images import open_photo
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.models import Brand, MediaType, Post, PostMedia
from app.services.storage import display_key, get_storage

logger = logging.getLogger(__name__)

AI_IMAGE_MAX_EDGE = 1280   # px, long edge
AI_MAX_PHOTOS = 4          # a carousel's first few say what it is about
PATCH = 28                 # the provider counts one visual token per 28x28 block

NOT_FOUND = "One of those photos isn't on a post of this brand."
NOT_A_PHOTO = "The AI writer reads photos only, not videos."
UNREADABLE = "One of the photos couldn't be read. Remove it and upload it again."


@dataclass
class AIImage:
    media_type: str
    data: bytes
    width: int
    height: int

    @property
    def tokens(self) -> int:
        """What the provider charges for it (its own rule, documented)."""
        return math.ceil(self.width / PATCH) * math.ceil(self.height / PATCH)

    @property
    def base64(self) -> str:
        return base64.standard_b64encode(self.data).decode("ascii")


def prepare(data: bytes) -> AIImage:
    """Upright pixels at most AI_IMAGE_MAX_EDGE long, as a JPEG (a GIF's
    first frame; transparency on white)."""
    img = open_photo(data)
    img.seek(0)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        background = Image.new("RGB", img.size, (255, 255, 255))
        background.paste(img, mask=img.getchannel("A"))
        img = background
    elif img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((AI_IMAGE_MAX_EDGE, AI_IMAGE_MAX_EDGE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return AIImage(media_type="image/jpeg", data=out.getvalue(), width=img.width, height=img.height)


async def load_post_photos(db, brand: Brand, media_ids: list[UUID]) -> list[AIImage]:
    """The photos, in the order asked, after checking each belongs to this brand."""
    if not media_ids:
        return []
    rows = (await db.execute(
        select(PostMedia).join(Post, Post.id == PostMedia.post_id)
        .where(PostMedia.id.in_(media_ids), Post.brand_id == brand.id)
    )).scalars().all()
    found = {m.id: m for m in rows}
    if any(media_id not in found for media_id in media_ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    if any(m.media_type != MediaType.IMAGE for m in rows):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, NOT_A_PHOTO)

    storage = get_storage()
    images = []
    for media_id in media_ids:
        key = display_key(found[media_id])   # the smaller copy when there is one
        try:
            data = await run_in_threadpool(storage.read, key)
            images.append(await run_in_threadpool(prepare, data))
        except Exception:  # noqa: BLE001 — missing file, storage down, undecodable
            logger.warning("[AI] could not read photo %s for the AI writer", media_id, exc_info=True)
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, UNREADABLE) from None
    return images
