"""Media storage — local disk for development, S3/R2 for real publishing.

post_media rows store a storage KEY, never a signed URL, so the approval
content-hash can't be invalidated by URL rotation. URLs are resolved here:
- display URL: what the frontend shows
- publish URL: a PUBLICLY FETCHABLE, time-limited URL for Meta's
  ingest-by-URL APIs (presigned S3 GET). Local storage cannot provide one,
  which is stated explicitly instead of failing deep inside an adapter.
"""
import logging
import os
import time
from datetime import datetime, timezone
from functools import lru_cache

from app.config import settings
from app.core.exceptions import PermanentPublishError

logger = logging.getLogger(__name__)

LOCAL_UPLOAD_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "uploads"
)


# Buckets serve a file as whatever it was uploaded as, "binary data" by
# default. Platforms that download by URL may refuse that, so say what it is.
# (Explicit: Python's own table depends on the version and the OS.)
_CONTENT_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".gif": "image/gif", ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
}


class LocalStorage:
    """Development backend: files on disk, served at /static/uploads."""

    def __init__(self) -> None:
        os.makedirs(LOCAL_UPLOAD_DIR, exist_ok=True)

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def read(self, key: str) -> bytes:
        with open(self._path(key), "rb") as f:
            return f.read()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                pass

    def display_url(self, key: str) -> str:
        return f"/static/uploads/{key}"

    def publish_url(self, key: str) -> str:
        raise PermanentPublishError(
            "Local storage cannot provide a publicly fetchable media URL. "
            "Meta downloads media by URL — configure STORAGE_BACKEND=s3 "
            "(S3/R2/MinIO with public reachability) for real publishing."
        )

    def _path(self, key: str) -> str:
        # keys are server-generated UUID names; basename guard regardless
        safe = os.path.normpath(key).lstrip(os.sep).replace("..", "")
        return os.path.join(LOCAL_UPLOAD_DIR, safe)


class S3Storage:
    """S3-compatible backend (AWS S3, Cloudflare R2, MinIO)."""

    def __init__(self) -> None:
        import boto3  # imported lazily: not needed for local dev

        self._client = boto3.client(
            "s3",
            region_name=settings.S3_REGION or None,
            endpoint_url=settings.S3_ENDPOINT_URL or None,
            aws_access_key_id=settings.S3_ACCESS_KEY_ID or None,
            aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY or None,
        )
        self._bucket = settings.S3_BUCKET

    def save(self, key: str, data: bytes) -> None:
        content_type = _CONTENT_TYPES.get(os.path.splitext(key)[1].lower(), "application/octet-stream")
        # Keys are new UUID names and a file is never changed in place, so
        # the browser may keep it as long as it likes.
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data, ACL="private",
                                ContentType=content_type,
                                CacheControl="private, max-age=31536000, immutable")

    def read(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception:  # noqa: BLE001
            pass

    def display_url(self, key: str) -> str:
        """A link for the app's own screens that stays the SAME for a while.

        A fresh presigned link differs on every call (it carries the signing
        second), so the browser took each refresh for a new picture: photos
        blanked and downloaded again on every refetch (2026-12-15). Signing at
        the start of a fixed window gives one link per photo per window, in
        every API process, and the browser cache does the rest. The link
        lasts two windows, so one handed out late in a window still has at
        least a full window to run."""
        window = settings.S3_DISPLAY_LINK_WINDOW_SECONDS
        signed_at = int(time.time()) // window * window
        try:
            return _kept_link(self, key, signed_at, 2 * window)
        except Exception:  # noqa: BLE001 — a working (if changing) link beats none
            logger.warning("stable display link failed for %s; using a fresh one", key, exc_info=True)
            return self._presign(key, settings.S3_PRESIGN_EXPIRY_SECONDS)

    def publish_url(self, key: str) -> str:
        # Bucket stays private; Meta fetches through a time-limited link.
        return self._presign(key, settings.S3_PRESIGN_EXPIRY_SECONDS)

    def _presign(self, key: str, expires: int) -> str:
        return self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires
        )

    def _presign_at(self, key: str, signed_at: int, expires: int) -> str:
        """The same presigned GET boto3 makes, but signed at a given time.

        boto3 always signs "now". The object's address comes from boto3 (so
        bucket addressing matches the client's settings); only the signing
        step is done here, with botocore's own S3 query signer."""
        from botocore.awsrequest import AWSRequest

        base_url = self._presign(key, expires).split("?", 1)[0]
        credentials = self._client._request_signer._credentials.get_frozen_credentials()
        region = self._client.meta.region_name
        request = AWSRequest(method="GET", url=base_url)
        signer = _fixed_time_query_auth()(credentials, "s3", region, expires=expires,
                                          signed_at=datetime.fromtimestamp(signed_at, timezone.utc))
        signer.add_auth(request)
        return request.url


@lru_cache(maxsize=20_000)
def _kept_link(storage: "S3Storage", key: str, signed_at: int, expires: int) -> str:
    """The link is the same for the whole window, so it is signed once: a screen
    with a hundred photos spent most of its time signing them again. Links of an
    earlier window drop out by themselves (about 10 MB when full)."""
    return storage._presign_at(key, signed_at, expires=expires)


@lru_cache
def _fixed_time_query_auth():
    """Defined lazily: botocore is only installed where S3 is used."""
    from botocore.auth import SIGV4_TIMESTAMP, S3SigV4QueryAuth

    class FixedTimeQueryAuth(S3SigV4QueryAuth):
        """botocore's S3 query signer, signing at `signed_at` instead of now.
        Mirrors SigV4Auth.add_auth with only the clock replaced."""

        def __init__(self, *args, signed_at: datetime, **kwargs):
            super().__init__(*args, **kwargs)
            self._signed_at = signed_at.replace(tzinfo=None)

        def add_auth(self, request):
            request.context["timestamp"] = self._signed_at.strftime(SIGV4_TIMESTAMP)
            self._modify_request_before_signing(request)
            canonical_request = self.canonical_request(request)
            string_to_sign = self.string_to_sign(request, canonical_request)
            signature = self.signature(string_to_sign, request)
            self._inject_signature_to_request(request, signature)

    return FixedTimeQueryAuth


def display_key(media) -> str:
    """The stored file the app's screens show: the small copy when there is one."""
    return (media.meta or {}).get("display_key") or media.storage_key


def stored_keys(media) -> list[str]:
    """Every stored file of one media item, for deleting it."""
    keys = [media.storage_key]
    for copy in ("display_key", "instagram_key"):
        if (media.meta or {}).get(copy):
            keys.append(media.meta[copy])
    return keys


def brand_logo_url(brand) -> str | None:
    """The brand's logo link, made when it is shown.

    An uploaded logo used to be saved as one signed link, which stopped
    working after 30 minutes on a private bucket (2026-12-15). The stored
    file's key is kept instead and a link is made each time. A logo link
    typed in by hand (no stored file) is shown as it is."""
    key = (brand.brand_guidelines or {}).get("_logo_storage_key")
    if key:
        return get_storage().display_url(key)
    return brand.logo_url


@lru_cache
def get_storage():
    if settings.STORAGE_BACKEND == "s3":
        return S3Storage()
    return LocalStorage()


async def delete_unreferenced_files(db, keys: list[str]) -> None:
    """Remove stored files AFTER the rows pointing at them are committed.

    Called once the database change is final, so a failed or slow delete can
    never leave a post pointing at a missing photo; the worst case is an
    orphaned file. A key some other row still uses is kept. Never raises:
    the customer's delete already succeeded.
    """
    if not keys:
        return
    from sqlalchemy import select
    from starlette.concurrency import run_in_threadpool

    from app.models import PostMedia

    still_used = set((await db.execute(
        select(PostMedia.storage_key).where(PostMedia.storage_key.in_(keys))
    )).scalars())
    storage = get_storage()
    for key in keys:
        if key in still_used:
            continue
        try:
            await run_in_threadpool(storage.delete, key)
        except Exception:  # noqa: BLE001
            logger.warning("could not delete stored file %s", key)
