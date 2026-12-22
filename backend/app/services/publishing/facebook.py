import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.constants import PLATFORM_CHAR_LIMITS
from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.meta_oauth import graph_url, meta_auth_params
from app.services.publishing.base import MediaItem, PublishProgress, SocialPublishAdapter

logger = logging.getLogger(__name__)

MAX_PHOTOS = 10   # Meta's docs name no limit; this is ours (MAX_MEDIA_PER_POST)
VIDEO_MIMES = frozenset({"video/mp4", "video/quicktime"})

# Meta error codes: 190/102 auth, 200-299 permissions; 1/2/4/17/341 transient
_AUTH_CODES = {190, 102}
_TRANSIENT_CODES = {1, 2, 4, 17, 341}


# Meta's "something went wrong on our side" codes. On the call that actually
# creates the post they mean the post MAY exist (1 = unknown error,
# 2 = service unavailable); rate limits (4, 17, 341) are refused up front.
_SERVER_SIDE_CODES = {1, 2}


def _error_body(resp: httpx.Response) -> dict:
    """Meta error body, or an empty dict for a non-JSON (HTML 502) response —
    which _classify_meta_error then treats as transient on 5xx."""
    try:
        return resp.json().get("error", {}) or {}
    except Exception:  # noqa: BLE001
        return {}


def _classify_meta_error(status_code: int, err: dict, context: str, *, final_write: bool = False):
    """Raise the right publish error for a failed Graph API call.

    final_write=True for the request that creates the post itself (Facebook
    /feed or /photos, Instagram media_publish): a server-side failure there
    can arrive AFTER the post was created, so it is an unknown outcome for a
    person to check, never an automatic retry that could post twice."""
    code = err.get("code")
    msg = err.get("message", f"{context} failed")
    if code in _AUTH_CODES or (isinstance(code, int) and 200 <= code <= 299):
        raise PermanentPublishError(f"{context}: Facebook auth/permission error ({code}): {msg}")
    if final_write and (status_code >= 500 or code in _SERVER_SIDE_CODES):
        raise UnknownOutcomePublishError(
            f"{context}: Facebook server error ({status_code}, code {code}) after the post was sent: {msg}")
    if code in _TRANSIENT_CODES or status_code >= 500:
        raise RetryablePublishError(f"{context}: Facebook transient error ({code}): {msg}")
    raise PermanentPublishError(f"{context}: {msg}")


class FacebookAdapter(SocialPublishAdapter):
    """Text, one photo, several photos, or one video, to a Page.

    Several photos are first uploaded unpublished (nobody sees them), then one
    /feed call publishes them together. Their ids are kept on the job, so a
    retry doesn't upload them again. In every case exactly one call puts
    something on the Page (`_post_final`), and a lost answer to it is an
    unknown outcome. Rules from Meta's docs, read 2026-12-22."""
    platform = "facebook"
    VIDEO_TIMEOUT_SECONDS = 180.0   # Facebook fetches the file before it answers

    def validate_media(self, media_urls: list[str], media=None, post_format="feed") -> list[str]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        videos = [m for m in items if m.kind == "video"]
        errors = []
        if videos and len(items) > 1:
            errors.append("Facebook takes photos or one video in a post, not both. Remove the others, "
                          "or leave Facebook out of this post.")
        if any(v.mime and v.mime not in VIDEO_MIMES for v in videos):
            errors.append("Facebook accepts MP4 or MOV videos. Replace the video, or leave Facebook out of this post.")
        if len(items) > MAX_PHOTOS:
            errors.append(f"Facebook posts can have at most {MAX_PHOTOS} photos.")
        return errors

    def publish(self, caption, media_urls, access_token, account_metadata, hashtags=None, cta=None,
                media=None, post_format="feed", progress=None) -> dict[str, Any]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        errors = self.validate_media(media_urls, items, post_format)
        if errors:
            raise PermanentPublishError("; ".join(errors))

        text = self.compose_text(caption, hashtags, cta)
        if len(text) > PLATFORM_CHAR_LIMITS["facebook"]:
            raise PermanentPublishError("Post exceeds Facebook's character limit.")

        # Mock simulation — NEVER honored in production (customers would see
        # fake "Published" results).
        if not settings.is_production and access_token.startswith("mock-"):
            mock_id = f"fb_mock_{uuid.uuid4().hex[:12]}"
            logger.info(f"[FacebookAdapter] MOCK publish with {len(items)} file(s): {mock_id}")
            return self._result(mock_id, "mock_simulation")

        page_id = account_metadata.get("page_id") or account_metadata.get("platform_account_id")
        if not page_id:
            raise PermanentPublishError("Missing page_id in Facebook account metadata.")

        auth = meta_auth_params(access_token)
        progress = progress or PublishProgress()
        progress.forget_if_old()
        try:
            with httpx.Client(timeout=30.0) as client:
                if not items:
                    path, payload = "feed", {"message": text}
                elif items[0].kind == "video":
                    path, payload = "videos", {"file_url": items[0].url, "description": text}
                elif len(items) == 1:
                    path, payload = "photos", {**self._photo(items[0]), "caption": text}
                else:
                    photo_ids = self._upload_photos(client, page_id, items, auth, progress)
                    path, payload = "feed", {"message": text, **{
                        f"attached_media[{i}]": json.dumps({"media_fbid": photo_id})
                        for i, photo_id in enumerate(photo_ids)}}
                return self._post_final(client, page_id, path, {**payload, **auth})
        except PermanentPublishError:
            progress.clear()  # trying again by hand starts from the files
            raise
        except httpx.TimeoutException as exc:
            raise RetryablePublishError(f"Facebook request timed out: {exc}") from exc
        except httpx.NetworkError as exc:
            raise RetryablePublishError(f"Facebook network error: {exc}") from exc

    @staticmethod
    def _photo(item: MediaItem) -> dict[str, str]:
        return {"url": item.url, **({"alt_text_custom": item.alt_text} if item.alt_text else {})}

    def _upload_photos(self, client, page_id: str, items: list[MediaItem], auth: dict,
                       progress: PublishProgress) -> list[str]:
        """Unpublished, so a failure here is safe to retry."""
        photo_ids = list(progress.data.get("photo_ids") or [])
        for item in items[len(photo_ids):]:
            resp = client.post(graph_url(f"/{page_id}/photos"),
                               data={**self._photo(item), "published": "false", **auth})
            if resp.status_code != 200:
                _classify_meta_error(resp.status_code, _error_body(resp), "Facebook photo upload")
            photo_ids.append(resp.json()["id"])
            progress.add(photo_ids=list(photo_ids))
        return photo_ids

    def _post_final(self, client, page_id: str, path: str, payload: dict) -> dict[str, Any]:
        """The irreversible call."""
        options = {"timeout": self.VIDEO_TIMEOUT_SECONDS} if path == "videos" else {}
        try:
            resp = client.post(graph_url(f"/{page_id}/{path}"), data=payload, **options)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            # The request may have reached Facebook and been posted.
            raise UnknownOutcomePublishError(f"Facebook publish request dropped: {exc}") from exc
        if resp.status_code != 200:
            _classify_meta_error(resp.status_code, _error_body(resp), "Facebook publish", final_write=True)
        try:
            data = resp.json()
        except ValueError:  # accepted, but the answer is unreadable: it IS posted
            data = {}
        return self._result(data.get("post_id") or data.get("id"), "live_api")

    @staticmethod
    def _result(post_id: str | None, mode: str) -> dict[str, Any]:
        return {"platform_post_id": post_id,
                "url": f"https://www.facebook.com/{post_id}" if post_id else None,
                "published_at": datetime.now(timezone.utc).isoformat(), "mode": mode}
