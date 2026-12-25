"""Photo files Facebook, Instagram and X accept.

Instagram takes only JPEG up to 8 MB; Facebook also takes PNG and GIF, up to
10 MB; X takes JPEG, PNG and WEBP up to 5 MB. Any other photo gets a JPEG copy (one, used for all) the first time it
is published there. The copy's key is kept in the photo's metadata, so retries
reuse it and deleting the photo deletes it too."""
import io
import os

from PIL import Image

from app.services.images import open_photo

from app.core.exceptions import PermanentPublishError

_MB = 1024 * 1024
ACCEPTED = {   # platform: (formats, largest file)
    "instagram": (frozenset({"image/jpeg"}), 8 * _MB),
    "facebook": (frozenset({"image/jpeg", "image/png", "image/gif"}), 10 * _MB),
    "x": (frozenset({"image/jpeg", "image/png", "image/webp"}), 5 * _MB),
}
MAX_EDGE = 2160   # Instagram shows at most 1440 px wide


def to_jpeg(data: bytes) -> bytes:
    img = open_photo(data)
    icc_profile = img.info.get("icc_profile") if img.mode in ("RGB", "RGBA", "P") else None
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        # JPEG has no transparency: put the picture on white, not black.
        img = img.convert("RGBA")
        page = Image.new("RGB", img.size, "white")
        page.paste(img, mask=img.getchannel("A"))
        img = page
    elif img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92, **({"icc_profile": icc_profile} if icc_profile else {}))
    return out.getvalue()


def sendable_key(media, storage, platform: str) -> str:
    """The stored file to send to Facebook, Instagram or X for one photo or video."""
    formats, max_bytes = ACCEPTED[platform]
    meta = media.meta or {}
    if getattr(media.media_type, "value", media.media_type) == "video":
        return media.storage_key
    if (meta.get("mime") is None or meta["mime"] in formats) and (meta.get("file_size") or 0) <= max_bytes:
        return media.storage_key
    if meta.get("instagram_key"):
        return meta["instagram_key"]

    original = storage.read(media.storage_key)
    try:
        jpeg = to_jpeg(original)
    except Exception as exc:  # noqa: BLE001 — a damaged picture stays damaged
        raise PermanentPublishError("A photo could not be converted to JPEG. Replace it and try again.") from exc
    key = f"{os.path.splitext(media.storage_key)[0]}-instagram.jpg"
    storage.save(key, jpeg)
    media.meta = {**meta, "instagram_key": key}
    return key
