"""X (Twitter) publisher: text and photos.

Each photo is uploaded first (nobody sees it), then one POST /2/tweets puts the
post on the profile. Only that last call is irreversible: a lost answer to it is
an unknown outcome, never a retry. X charges for each call, so uploaded photos
are kept on the job and a retry does not pay for them again. Rules from X's
docs, read 2026-12-22.

Videos and GIFs are not supported yet (they need X's upload in parts).
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.constants import PLATFORM_CHAR_LIMITS
from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.publishing.base import MediaItem, PublishProgress, SocialPublishAdapter, download_photo
from app.services.publishing.x_text import weighted_length

logger = logging.getLogger(__name__)

API = "https://api.x.com/2"
MAX_PHOTOS = 20
MAX_PHOTO_BYTES = 5 * 1024 * 1024
ALT_TEXT_MAX = 1000


def _raise_for(resp: httpx.Response, context: str, *, final_write: bool = False):
    code = resp.status_code
    try:
        body = resp.json()
        body = body if isinstance(body, dict) else {}
    except ValueError:
        body = {}
    detail = str(body.get("detail") or body.get("title") or "")[:300]
    if code == 402 or "credits-depleted" in str(body.get("type")):
        raise PermanentPublishError("Your X developer account has no credits left. Add credits at console.x.com, "
                                    "then try again.")
    if code == 429:
        raise RetryablePublishError(f"{context}: X rate limit (429); will retry.")
    if code == 401:
        raise PermanentPublishError(f"{context}: X did not accept the login (401). Reconnect the X account.")
    if code >= 500:
        if final_write:
            raise UnknownOutcomePublishError(f"{context}: X answered with a server error (HTTP {code}).")
        raise RetryablePublishError(f"{context}: X server error (HTTP {code}); will retry.")
    if code == 403:
        raise PermanentPublishError(f"{context}: X refused this post (403). It may repeat a recent post. {detail}")
    raise PermanentPublishError(f"{context}: HTTP {code}. {detail}")


class XAdapter(SocialPublishAdapter):
    platform = "x"

    def text_length(self, text: str) -> int:
        return weighted_length(text)

    def validate_media(self, media_urls: list[str], media=None, post_format="feed") -> list[str]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        errors = []
        if any(m.kind == "video" for m in items):
            errors.append("X video posts are not supported yet. Remove the video, or leave X out of this post.")
        if any(m.mime == "image/gif" for m in items):
            errors.append("X accepts JPG, PNG or WEBP photos here, not GIFs. Replace the GIF, or leave X out of this post.")
        if len(items) > MAX_PHOTOS:
            errors.append(f"X posts can have at most {MAX_PHOTOS} photos.")
        return errors

    def publish(self, caption, media_urls, access_token, account_metadata, hashtags=None, cta=None,
                media=None, post_format="feed", progress=None) -> dict[str, Any]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        text = self.compose_text(caption, hashtags, cta)
        errors = self.validate_media(media_urls, items, post_format)
        if weighted_length(text) > PLATFORM_CHAR_LIMITS["x"]:
            errors.append("Post exceeds X's 280-character limit.")
        if errors:
            raise PermanentPublishError("; ".join(errors))

        # Mock simulation — NEVER honored in production.
        if not settings.is_production and access_token.startswith("mock-"):
            return self._result(f"x_mock_{uuid.uuid4().hex[:12]}", "mock_simulation")

        progress = progress or PublishProgress()
        progress.forget_if_old()
        try:
            with httpx.Client(timeout=60.0, headers={"Authorization": f"Bearer {access_token}"}) as client:
                media_ids = self._upload_photos(client, items, progress)
                body: dict[str, Any] = {"text": text}
                if media_ids:
                    body["media"] = {"media_ids": media_ids}
                return self._post_final(client, body)
        except PermanentPublishError:
            progress.clear()  # trying again by hand starts from the files
            raise
        except httpx.TimeoutException as exc:
            raise RetryablePublishError(f"X request timed out: {exc}") from exc
        except httpx.NetworkError as exc:
            raise RetryablePublishError(f"X network error: {exc}") from exc

    @staticmethod
    def _upload_photos(client: httpx.Client, items: list[MediaItem], progress: PublishProgress) -> list[str]:
        media_ids = list(progress.data.get("media_ids") or [])
        for item in items[len(media_ids):]:
            with httpx.Client(timeout=60.0) as storage:  # our storage must never see the X login
                data = download_photo(storage, item.url, "X")
            if len(data) > MAX_PHOTO_BYTES:
                raise PermanentPublishError("A photo is larger than X's 5 MB limit. Use a smaller photo.")
            up = client.post(f"{API}/media/upload", data={"media_category": "tweet_image"},
                             files={"media": ("photo", data, item.mime or "image/jpeg")})
            if up.status_code not in (200, 201):
                _raise_for(up, "X photo upload")
            try:
                media_id = up.json()["data"]["id"]
            except (KeyError, TypeError, ValueError) as exc:
                raise RetryablePublishError("X photo upload returned an unexpected answer.") from exc
            if item.alt_text:
                alt = client.post(f"{API}/media/metadata", json={
                    "id": media_id, "metadata": {"alt_text": {"text": item.alt_text[:ALT_TEXT_MAX]}}})
                if alt.status_code not in (200, 201):
                    _raise_for(alt, "X photo description")
            media_ids.append(media_id)
            progress.add(media_ids=list(media_ids))
        return media_ids

    def _post_final(self, client: httpx.Client, body: dict) -> dict[str, Any]:
        """The irreversible call."""
        try:
            resp = client.post(f"{API}/tweets", json=body)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise UnknownOutcomePublishError(f"X publish request dropped: {exc}") from exc
        if resp.status_code not in (200, 201):
            _raise_for(resp, "X publish", final_write=True)
        try:
            post_id = resp.json()["data"]["id"]
        except (KeyError, TypeError, ValueError):  # accepted, but unreadable: it IS posted
            post_id = None
        return self._result(post_id, "live_api")

    @staticmethod
    def _result(post_id: str | None, mode: str) -> dict[str, Any]:
        return {"platform_post_id": post_id,
                "url": f"https://x.com/i/web/status/{post_id}" if post_id else None,
                "published_at": datetime.now(timezone.utc).isoformat(), "mode": mode}
