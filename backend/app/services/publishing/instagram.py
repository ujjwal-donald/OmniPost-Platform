"""Instagram publisher: photo, carousel, Reel and Story.

Meta downloads every file from a link, so publishing takes three steps:
  1. create a container (a carousel needs one per item, then a parent);
  2. wait until Meta has processed it;
  3. media_publish, the ONLY call that puts anything on the page.

Processing a video can outlast one attempt. Container ids are saved on the
publish job as they are made (PublishProgress), so a retry carries on with the
same containers. That also protects against posting twice: after a dropped
media_publish, the saved container tells us whether it went out.

Rules from Meta's content publishing docs, read 2026-12-22.
"""
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.constants import IG_ASPECT_RATIO_MAX, IG_ASPECT_RATIO_MIN, PLATFORM_CHAR_LIMITS
from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.meta_oauth import graph_url, meta_auth_params
from app.services.publishing.base import MediaItem, PublishProgress, SocialPublishAdapter
from app.services.publishing.facebook import VIDEO_MIMES, _classify_meta_error, _error_body

logger = logging.getLogger(__name__)

MAX_CAROUSEL_ITEMS = 10  # Meta's guide says 20, its error list says 10: the safe one
MIN_VIDEO_SECONDS = 3
MAX_REEL_SECONDS = 15 * 60
MAX_STORY_VIDEO_SECONDS = 60
_ROUNDING = 0.01  # a 1080x1351 photo is still "4:5"


def _video_errors(video: MediaItem, what: str, longest: int | None) -> list[str]:
    errors = []
    if video.mime and video.mime not in VIDEO_MIMES:
        errors.append(f"Instagram accepts MP4 or MOV videos, not {video.mime.split('/')[-1].upper()}.")
    if video.duration_seconds is not None:
        if video.duration_seconds < MIN_VIDEO_SECONDS:
            errors.append(f"{what} must be at least {MIN_VIDEO_SECONDS} seconds long.")
        elif longest and video.duration_seconds > longest + 0.5:
            limit = f"{longest} seconds" if longest <= 60 else f"{longest // 60} minutes"
            errors.append(f"{what} can be at most {limit} long; this one is "
                          f"{int(video.duration_seconds // 60)}:{int(video.duration_seconds % 60):02d}.")
    return errors


class InstagramAdapter(SocialPublishAdapter):
    platform = "instagram"
    POLL_INTERVAL_SECONDS = 3.0
    POLLS_PHOTO = 10   # per attempt, shared by all of a carousel's containers
    POLLS_VIDEO = 20

    # ── Validation ────────────────────────────────────────────────────
    def has_text(self, post_format: str = "feed") -> bool:
        return post_format != "story"

    def validate_media(self, media_urls: list[str], media=None, post_format: str = "feed") -> list[str]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        videos = [m for m in items if m.kind == "video"]

        if post_format == "reel":
            if len(items) != 1 or not videos:
                return ["A Reel is exactly one video. Attach one video and nothing else, "
                        "or choose another Instagram format."]
            return _video_errors(items[0], "A Reel", MAX_REEL_SECONDS)

        if not items:
            return ["Instagram requires at least one image."]
        errors = []
        if any(m.mime == "image/gif" for m in items):
            errors.append("Instagram doesn't accept GIFs. Use a JPG, PNG or WEBP photo.")

        if post_format == "story":
            if len(items) != 1:
                errors.append("A Story is one photo or one video. Remove the others, "
                              "or choose another Instagram format.")
            elif videos:
                errors += _video_errors(items[0], "A Story video", MAX_STORY_VIDEO_SECONDS)
            return errors

        if len(items) == 1 and videos:
            errors.append("Instagram posts a single video as a Reel. Choose Reel as the Instagram format.")
        elif len(items) > MAX_CAROUSEL_ITEMS:
            errors.append(f"An Instagram carousel can have at most {MAX_CAROUSEL_ITEMS} photos and videos.")
        elif videos:
            for problem in dict.fromkeys(e for v in videos for e in _video_errors(v, "A carousel video", None)):
                errors.append(problem)
        if len(items) == 1 and (ratio := items[0].aspect_ratio) is not None:
            if ratio < IG_ASPECT_RATIO_MIN - _ROUNDING:
                errors.append("This photo is too tall for an Instagram post (4:5 at most). "
                              "Crop it, or post it as a Story.")
            elif ratio > IG_ASPECT_RATIO_MAX + _ROUNDING:
                errors.append("This photo is too wide for an Instagram post (1.91:1 at most). Crop it.")
        return errors

    def media_warnings(self, media: list[MediaItem], post_format: str = "feed") -> list[str]:
        if post_format == "story":
            return ["Stories have no caption: only the photo or video is posted."]
        if post_format == "feed" and len(media) > 1:
            ratios = [m.aspect_ratio for m in media if m.aspect_ratio]
            if ratios and max(ratios) - min(ratios) > 0.02:
                return ["Instagram crops every photo in a carousel to the shape of the first one."]
        return []

    # ── Publishing ────────────────────────────────────────────────────
    def publish(self, caption, media_urls, access_token, account_metadata, hashtags=None, cta=None,
                media=None, post_format="feed", progress=None) -> dict[str, Any]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        errors = self.validate_media(media_urls, items, post_format)
        if errors:
            raise PermanentPublishError("; ".join(errors))

        text = self.compose_text(caption, hashtags, cta) if self.has_text(post_format) else ""
        if len(text) > PLATFORM_CHAR_LIMITS["instagram"]:
            raise PermanentPublishError("Caption exceeds Instagram's 2,200 character limit.")

        if not settings.is_production and access_token.startswith("mock-"):
            mock_id = f"ig_mock_{uuid.uuid4().hex[:12]}"
            logger.info(f"[InstagramAdapter] MOCK publish ({post_format}, {len(items)} item(s)): {mock_id}")
            return self._result(mock_id, f"https://instagram.com/p/{mock_id}", post_format, "mock_simulation")

        ig_user_id = account_metadata.get("ig_user_id") or account_metadata.get("platform_account_id")
        if not ig_user_id:
            raise PermanentPublishError("Missing ig_user_id in Instagram account metadata.")

        # Meta DOWNLOADS each file from its URL: it must be public/presigned.
        if any(m.url.startswith("/") for m in items):
            raise PermanentPublishError(
                "Instagram requires a publicly reachable media URL; configure S3/R2 storage."
            )

        progress = progress or PublishProgress()
        progress.forget_if_old()
        try:
            with httpx.Client(timeout=30.0) as client:
                run = _Run(self, client, ig_user_id, access_token, progress,
                           polls=self.POLLS_VIDEO if any(m.kind == "video" for m in items) else self.POLLS_PHOTO)
                creation_id = progress.data.get("creation_id")
                if not creation_id:
                    run.check_daily_limit()
                    creation_id = run.create(items, text, post_format)
                if run.wait(creation_id) == "PUBLISHED":
                    # An earlier attempt lost Meta's answer, but the post went out.
                    logger.warning("[InstagramAdapter] container was already published by an earlier attempt")
                    return self._result(None, None, post_format, "live_api")
                media_id = run.publish(creation_id)
                return self._result(media_id, run.permalink(media_id), post_format, "live_api")
        except PermanentPublishError:
            progress.clear()  # trying again by hand starts from the files
            raise
        except httpx.TimeoutException as exc:
            raise RetryablePublishError(f"Instagram request timed out: {exc}") from exc
        except httpx.NetworkError as exc:
            raise RetryablePublishError(f"Instagram network error: {exc}") from exc

    @staticmethod
    def _result(media_id: str | None, url: str | None, post_format: str, mode: str) -> dict[str, Any]:
        return {"platform_post_id": media_id, "url": url, "format": post_format,
                "published_at": datetime.now(timezone.utc).isoformat(), "mode": mode}


class _Run:
    """One publishing attempt: the open connection, the account and the wait left."""

    def __init__(self, adapter, client, ig_user_id, token, progress: PublishProgress, polls: int):
        self.adapter, self.client, self.user, self.progress, self.polls = adapter, client, ig_user_id, progress, polls
        self.auth = meta_auth_params(token)

    def check_daily_limit(self) -> None:
        """Say plainly that the day's allowance is used up. Meta enforces the
        limit itself, so if this question fails, carry on."""
        try:
            resp = self.client.get(graph_url(f"/{self.user}/content_publishing_limit"),
                                   params={"fields": "quota_usage,config", **self.auth})
            row = resp.json()["data"][0] if resp.status_code == 200 else {}
            used, total = row.get("quota_usage"), (row.get("config") or {}).get("quota_total")
        except Exception:  # noqa: BLE001
            logger.warning("[InstagramAdapter] could not read the publishing limit", exc_info=True)
            return
        if used is not None and total and used >= total:
            raise PermanentPublishError(
                f"This Instagram account has used its {total} posts for the last 24 hours. Try again later.")

    def create(self, items: list[MediaItem], text: str, post_format: str) -> str:
        if post_format == "feed" and len(items) > 1:
            children = list(self.progress.data.get("children") or [])
            for item in items[len(children):]:
                children.append(self._container({**self._source(item), "is_carousel_item": "true"}))
                self.progress.add(children=children)
            for child in children:
                self.wait(child)
            params = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": text}
        else:
            params = self._source(items[0])
            if post_format == "story":
                params = {k: v for k, v in params.items() if k != "alt_text"} | {"media_type": "STORIES"}
            else:
                params["caption"] = text
                if post_format == "reel":
                    params["media_type"] = "REELS"
        creation_id = self._container(params)
        self.progress.add(creation_id=creation_id)
        return creation_id

    @staticmethod
    def _source(item: MediaItem) -> dict[str, str]:
        if item.kind == "video":
            return {"media_type": "VIDEO", "video_url": item.url}
        return {"image_url": item.url, **({"alt_text": item.alt_text[:1000]} if item.alt_text else {})}

    def _container(self, params: dict[str, str]) -> str:
        resp = self.client.post(graph_url(f"/{self.user}/media"), data={**params, **self.auth})
        if resp.status_code != 200:
            _classify_meta_error(resp.status_code, _error_body(resp), "Instagram container")
        return resp.json()["id"]

    def wait(self, container_id: str) -> str:
        """FINISHED or PUBLISHED. Still processing when the waiting time is
        used up is a retry, which continues with the same container."""
        while self.polls > 0:
            self.polls -= 1
            resp = self.client.get(graph_url(f"/{container_id}"),
                                   params={"fields": "status_code,status", **self.auth})
            if resp.status_code == 200:
                body = resp.json()
                code = body.get("status_code")
                if code in ("FINISHED", "PUBLISHED"):
                    return code
                if code == "ERROR":
                    detail = f" ({body['status']})" if body.get("status") else ""
                    raise PermanentPublishError(f"Instagram could not process the media{detail}.")
                if code == "EXPIRED":
                    self.progress.clear()
                    raise RetryablePublishError("Instagram's copy of the media expired; will send it again.")
            time.sleep(self.adapter.POLL_INTERVAL_SECONDS)
        raise RetryablePublishError("Instagram is still processing the media; will check again.")

    def publish(self, creation_id: str) -> str | None:
        """The irreversible call."""
        try:
            resp = self.client.post(graph_url(f"/{self.user}/media_publish"),
                                    data={"creation_id": creation_id, **self.auth})
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise UnknownOutcomePublishError(f"Instagram media_publish request dropped: {exc}") from exc
        if resp.status_code != 200:
            _classify_meta_error(resp.status_code, _error_body(resp), "Instagram publish", final_write=True)
        try:
            return resp.json().get("id")
        except ValueError:  # accepted, but the answer is unreadable: it IS posted
            return None

    def permalink(self, media_id: str | None) -> str | None:
        """The post's public address. It is already live: never fail here."""
        if not media_id:
            return None
        try:
            resp = self.client.get(graph_url(f"/{media_id}"), params={"fields": "permalink", **self.auth})
            return resp.json().get("permalink") if resp.status_code == 200 else None
        except Exception:  # noqa: BLE001
            logger.warning("[InstagramAdapter] could not read the permalink of %s", media_id)
            return None
