from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, ClassVar

import httpx

from app.config import settings
from app.core.constants import PLATFORM_CHAR_LIMITS
from app.core.exceptions import PermanentPublishError, RetryablePublishError  # noqa: F401 (re-export)


@dataclass(frozen=True)
class MediaItem:
    """One attached photo or video, in carousel order, as an adapter sees it.

    `url` is the same publicly fetchable URL that is in `media_urls`
    (a placeholder during validation). Adapters that only need URLs can
    ignore this; LinkedIn needs the type, format and alt text."""
    url: str
    kind: str = "image"          # "image" | "video"
    mime: str | None = None      # e.g. "image/webp"; None when unknown
    alt_text: str | None = None
    width: int | None = None     # None: uploaded before sizes were kept, or unreadable
    height: int | None = None
    duration_seconds: float | None = None

    @property
    def aspect_ratio(self) -> float | None:
        return self.width / self.height if self.width and self.height else None

    @classmethod
    def from_post_media(cls, media, url: str) -> "MediaItem":
        kind = getattr(media.media_type, "value", media.media_type)
        meta = media.meta or {}
        return cls(
            url=url,
            kind="video" if kind == "video" else "image",
            mime=meta.get("mime"),
            alt_text=media.alt_text or None,
            width=meta.get("width"),
            height=meta.get("height"),
            duration_seconds=meta.get("duration_seconds"),
        )


@dataclass
class PublishProgress:
    """What a publish has prepared so far, kept on its job between attempts.
    `on_save` stores it at once: a crash right after must not lose it."""
    # Meta deletes unpublished uploads after 24 hours; stop using ours a bit sooner.
    LIFETIME: ClassVar[timedelta] = timedelta(hours=23)

    data: dict[str, Any] = field(default_factory=dict)
    on_save: Callable[[dict[str, Any]], None] = lambda data: None

    def save(self, data: dict[str, Any]) -> None:
        self.data = data
        self.on_save(data)

    def add(self, **changes) -> None:
        started = self.data.get("started_at") or datetime.now(timezone.utc).isoformat()
        self.save({**self.data, "started_at": started, **changes})

    def clear(self) -> None:
        if self.data:
            self.save({})

    def forget_if_old(self) -> None:
        started = self.data.get("started_at")
        if started and datetime.now(timezone.utc) - datetime.fromisoformat(started) > self.LIFETIME:
            self.clear()


def download_photo(client: httpx.Client, url: str, platform_name: str) -> bytes:
    """Fetch a stored photo (a presigned storage URL) for a platform that takes
    the file itself. `client` must not carry the platform's login."""
    if url.startswith("/"):
        raise PermanentPublishError(
            f"{platform_name} needs the photo from cloud storage; configure STORAGE_BACKEND=s3.")
    limit = settings.MAX_IMAGE_SIZE_MB * 1024 * 1024
    with client.stream("GET", url) as resp:
        if resp.status_code != 200:
            raise RetryablePublishError(f"Could not read the stored photo (HTTP {resp.status_code}); will retry.")
        chunks, total = [], 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > limit:
                raise PermanentPublishError(f"A photo is larger than {settings.MAX_IMAGE_SIZE_MB} MB.")
            chunks.append(chunk)
    return b"".join(chunks)


class SocialPublishAdapter(ABC):
    """Base for platform publishers.

    publish() receives media as PUBLICLY FETCHABLE URLs already resolved by
    the storage service (presigned S3 GETs). Adapters never see storage keys.
    `media`, when given, describes the same files in the same order.

    Returns a FILTERED result only — {"platform_post_id", "url",
    "published_at"} — raw provider responses are never persisted upstream.

    Raises RetryablePublishError (rate limit, timeout, 5xx) or
    PermanentPublishError (auth, permissions, content policy).
    """

    @abstractmethod
    def publish(
        self,
        caption: str,
        media_urls: list[str],
        access_token: str,
        account_metadata: dict[str, Any],
        hashtags: list[str] | None = None,
        cta: str | None = None,
        media: list[MediaItem] | None = None,
        post_format: str = "feed",
        progress: PublishProgress | None = None,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    def validate_media(self, media_urls: list[str], media: list[MediaItem] | None = None,
                       post_format: str = "feed") -> list[str]:
        """Platform constraint check. Returns error strings (empty = valid)."""
        ...

    def media_warnings(self, media: list[MediaItem], post_format: str = "feed") -> list[str]:
        """Things that don't stop the post but would surprise its author."""
        return []

    def has_text(self, post_format: str = "feed") -> bool:
        """False for formats that show no caption (Instagram Stories)."""
        return True

    platform: str = ""        # set by each adapter; keys PLATFORM_CHAR_LIMITS
    cta_emoji: str = "👉"

    def render_text(self, caption: str, hashtags: list[str] | None, cta: str | None) -> str:
        return self.compose_text(caption, hashtags, cta, emoji=self.cta_emoji)

    def text_length(self, text: str) -> int:
        """Characters as the platform counts them."""
        return len(text)

    def validate_text(self, text: str) -> list[str]:
        limit = PLATFORM_CHAR_LIMITS.get(self.platform)
        length = self.text_length(text)
        if limit and length > limit:
            return [f"Text is {length:,} characters; the {self.platform} limit is {limit:,}."]
        if not text.strip():
            return ["Post text is empty."]
        return []

    @staticmethod
    def compose_text(caption: str, hashtags: list[str] | None, cta: str | None, emoji: str = "👉") -> str:
        text = caption or ""
        if hashtags:
            tags = " ".join(h if h.startswith("#") else f"#{h}" for h in hashtags)
            text = f"{text}\n\n{tags}"
        if cta:
            text = f"{text}\n\n{emoji} {cta}"
        return text
