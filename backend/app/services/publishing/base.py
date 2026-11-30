from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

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

    @classmethod
    def from_post_media(cls, media, url: str) -> "MediaItem":
        kind = getattr(media.media_type, "value", media.media_type)
        return cls(
            url=url,
            kind="video" if kind == "video" else "image",
            mime=(media.meta or {}).get("mime"),
            alt_text=media.alt_text or None,
        )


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
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    def validate_media(self, media_urls: list[str], media: list[MediaItem] | None = None) -> list[str]:
        """Platform constraint check. Returns error strings (empty = valid)."""
        ...

    platform: str = ""        # set by each adapter; keys PLATFORM_CHAR_LIMITS
    cta_emoji: str = "👉"

    def render_text(self, caption: str, hashtags: list[str] | None, cta: str | None) -> str:
        return self.compose_text(caption, hashtags, cta, emoji=self.cta_emoji)

    def validate_text(self, text: str) -> list[str]:
        limit = PLATFORM_CHAR_LIMITS.get(self.platform)
        if limit and len(text) > limit:
            return [f"Text is {len(text):,} characters; the {self.platform} limit is {limit:,}."]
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
