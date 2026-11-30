"""LinkedIn publisher: text, one photo, or several photos (2–20).

Uses LinkedIn's versioned REST API (Images API + Posts API), which replaced
the older ugcPosts and Assets APIs.

A post with photos takes these steps:
  1. for each photo: initializeUpload → PUT the bytes → wait until LinkedIn
     reports the image AVAILABLE;
  2. one POST /rest/posts that references the image URNs.
Only step 2 makes anything public. A failure during step 1 is safe to retry
(it leaves unused uploads on LinkedIn's side, nothing on the page). Step 2
is the irreversible call: a dropped connection or a server error there is an
unknown outcome for a person to check, never an automatic retry.

Videos are not supported yet (they need LinkedIn's separate Videos API).
"""
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.constants import PLATFORM_CHAR_LIMITS
from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.publishing.base import MediaItem, SocialPublishAdapter

logger = logging.getLogger(__name__)

REST_BASE = "https://api.linkedin.com/rest"

# LinkedIn's Images API accepts JPG, PNG and GIF only.
SUPPORTED_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/gif"})
MAX_IMAGES = 20  # multi-image posts take 2–20 images

# Characters LinkedIn's "little text" format reserves. Unescaped, they can be
# read as markup (mentions, templates) instead of the text the client approved.
_RESERVED = frozenset("\\|{}@[]()<>*_~#")


def escape_little_text(text: str) -> str:
    """Escape LinkedIn's reserved characters so the post reads exactly as
    approved. A '#' directly followed by a letter or digit is left alone: that
    is a hashtag, which LinkedIn turns into a link as in its own composer."""
    out = []
    for i, ch in enumerate(text):
        if ch == "#" and i + 1 < len(text) and text[i + 1].isalnum():
            out.append(ch)
        elif ch in _RESERVED:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        msg = body.get("message") if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001 — non-JSON body (e.g. an HTML 502 page)
        msg = None
    return str(msg or resp.text or "")[:300]


def _raise_for(resp: httpx.Response, context: str, *, final_write: bool = False):
    """Raise the right publish error for a failed LinkedIn call.

    final_write=True only for POST /rest/posts: a server error there can
    arrive after the post was created, so it is an unknown outcome."""
    code = resp.status_code
    msg = _error_message(resp)
    if code == 429:
        raise RetryablePublishError(f"{context}: LinkedIn rate limit (429); will retry.")
    if code == 401:
        raise PermanentPublishError(
            f"{context}: LinkedIn did not accept the sign-in (401). Reconnect the LinkedIn account. {msg}")
    if code == 403:
        raise PermanentPublishError(
            f"{context}: LinkedIn refused permission (403). The connected person must be an admin or content "
            f"admin of the page, and the app needs posting permission. {msg}")
    if code >= 500:
        if final_write:
            raise UnknownOutcomePublishError(f"{context}: LinkedIn server error {code} after the post was sent")
        raise RetryablePublishError(f"{context}: LinkedIn server error {code}; will retry.")
    raise PermanentPublishError(f"{context}: LinkedIn returned {code}. {msg}")


class LinkedInAdapter(SocialPublishAdapter):
    platform = "linkedin"
    cta_emoji = "🔗"
    IMAGE_POLL_ATTEMPTS = 10
    IMAGE_POLL_INTERVAL_SECONDS = 2.0

    # ── Validation ────────────────────────────────────────────────────
    def validate_media(self, media_urls: list[str], media: list[MediaItem] | None = None) -> list[str]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        errors = []
        if any(m.kind == "video" for m in items):
            errors.append("LinkedIn video posts are not supported yet. Remove the video, "
                          "or leave LinkedIn out of this post.")
        wrong_format = [m for m in items if m.kind == "image" and m.mime and m.mime not in SUPPORTED_IMAGE_MIMES]
        if wrong_format:
            kinds = ", ".join(sorted({m.mime.split("/")[-1].upper() for m in wrong_format}))
            errors.append(f"LinkedIn accepts JPG, PNG or GIF photos. Replace the {kinds} photo, "
                          "or leave LinkedIn out of this post.")
        if len(items) > MAX_IMAGES:
            errors.append(f"LinkedIn allows at most {MAX_IMAGES} photos in one post.")
        return errors

    # ── Publishing ────────────────────────────────────────────────────
    def publish(self, caption, media_urls, access_token, account_metadata, hashtags=None, cta=None,
                media=None) -> dict[str, Any]:
        items = media if media is not None else [MediaItem(url=u) for u in media_urls]
        errors = self.validate_media(media_urls, items)
        if errors:
            raise PermanentPublishError("; ".join(errors))

        text = self.compose_text(caption, hashtags, cta, emoji=self.cta_emoji)
        if len(text) > PLATFORM_CHAR_LIMITS["linkedin"]:
            raise PermanentPublishError("Post exceeds LinkedIn's 3,000 character limit.")

        if not settings.is_production and access_token.startswith("mock-"):
            mock_id = f"urn:li:share:mock_{uuid.uuid4().hex[:10]}"
            logger.info(f"[LinkedInAdapter] MOCK publish with {len(items)} image(s): {mock_id}")
            return {
                "platform_post_id": mock_id,
                "url": f"https://www.linkedin.com/feed/update/{mock_id}",
                "published_at": datetime.now(timezone.utc).isoformat(),
                "mode": "mock_simulation",
                "image_count": len(items),
            }

        author_urn = account_metadata.get("author_urn") or (
            f"urn:li:organization:{account_metadata.get('platform_account_id')}"
        )

        try:
            with httpx.Client(timeout=60.0) as client:
                image_urns = [self._upload_image(client, access_token, author_urn, item) for item in items]
                body = self._post_body(author_urn, escape_little_text(text), image_urns, items)

                # The irreversible call: a timeout or dropped connection means
                # the post may already exist → unknown outcome, never a retry.
                try:
                    resp = client.post(f"{REST_BASE}/posts", headers=self._headers(access_token), json=body)
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    raise UnknownOutcomePublishError(f"LinkedIn publish request dropped: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise RetryablePublishError(f"LinkedIn request timed out: {exc}") from exc
        except httpx.NetworkError as exc:
            raise RetryablePublishError(f"LinkedIn network error: {exc}") from exc

        if resp.status_code not in (200, 201):
            _raise_for(resp, "LinkedIn publish", final_write=True)

        post_urn = resp.headers.get("x-restli-id")
        if not post_urn:
            try:
                post_urn = resp.json().get("id")
            except Exception:  # noqa: BLE001 — 201 responses usually have no body
                post_urn = None
        return {
            "platform_post_id": post_urn,
            "url": f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else None,
            "published_at": datetime.now(timezone.utc).isoformat(),
            "mode": "live_api",
            "image_count": len(image_urns),
        }

    # ── Helpers ───────────────────────────────────────────────────────
    @staticmethod
    def _headers(access_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access_token}",
            "LinkedIn-Version": settings.LINKEDIN_API_VERSION,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _post_body(author_urn: str, commentary: str, image_urns: list[str], items: list[MediaItem]) -> dict:
        body: dict[str, Any] = {
            "author": author_urn,
            "commentary": commentary,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }

        def image_ref(urn: str, item: MediaItem) -> dict:
            ref = {"id": urn}
            if item.alt_text:
                ref["altText"] = item.alt_text[:4086]
            return ref

        if len(image_urns) == 1:
            body["content"] = {"media": image_ref(image_urns[0], items[0])}
        elif image_urns:
            body["content"] = {"multiImage": {"images": [image_ref(u, i) for u, i in zip(image_urns, items)]}}
        return body

    def _upload_image(self, client: httpx.Client, access_token: str, owner_urn: str, item: MediaItem) -> str:
        """Upload one photo and return its image URN once LinkedIn can serve it."""
        init = client.post(
            f"{REST_BASE}/images?action=initializeUpload",
            headers=self._headers(access_token),
            json={"initializeUploadRequest": {"owner": owner_urn}},
        )
        if init.status_code != 200:
            _raise_for(init, "LinkedIn image upload setup")
        try:
            value = init.json()["value"]
            upload_url, image_urn = value["uploadUrl"], value["image"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RetryablePublishError("LinkedIn image upload setup returned an unexpected answer.") from exc

        data = self._download(client, item.url)
        upload_headers = {"Authorization": f"Bearer {access_token}"}
        if item.mime:
            upload_headers["Content-Type"] = item.mime
        put = client.put(upload_url, headers=upload_headers, content=data)
        if put.status_code not in (200, 201):
            _raise_for(put, "LinkedIn image upload")

        self._wait_until_available(client, access_token, image_urn)
        return image_urn

    @staticmethod
    def _download(client: httpx.Client, url: str) -> bytes:
        """Fetch the stored photo (a presigned storage URL) to send to LinkedIn."""
        if url.startswith("/"):
            raise PermanentPublishError(
                "LinkedIn needs the photo from cloud storage; configure STORAGE_BACKEND=s3.")
        limit = settings.MAX_IMAGE_SIZE_MB * 1024 * 1024
        with client.stream("GET", url) as resp:  # no LinkedIn headers: this goes to our storage
            if resp.status_code != 200:
                raise RetryablePublishError(f"Could not read the stored photo (HTTP {resp.status_code}); will retry.")
            chunks, total = [], 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > limit:
                    raise PermanentPublishError(f"A photo is larger than {settings.MAX_IMAGE_SIZE_MB} MB.")
                chunks.append(chunk)
        return b"".join(chunks)

    def _wait_until_available(self, client: httpx.Client, access_token: str, image_urn: str) -> None:
        for attempt in range(self.IMAGE_POLL_ATTEMPTS):
            resp = client.get(f"{REST_BASE}/images/{image_urn}", headers=self._headers(access_token))
            if resp.status_code == 403:
                # Reading image status needs a scope a member-only token may
                # lack; posting may still work, and the post call will say so.
                logger.warning("[LinkedInAdapter] cannot read image status (403); continuing without waiting")
                return
            if resp.status_code == 200:
                status = (resp.json() or {}).get("status")
                if status == "AVAILABLE":
                    return
                if status == "PROCESSING_FAILED":
                    raise PermanentPublishError(
                        "LinkedIn could not process a photo. Check it is a normal JPG, PNG or GIF "
                        "under 36 megapixels.")
            elif resp.status_code == 429 or resp.status_code >= 500:
                pass  # temporary; keep waiting
            else:
                _raise_for(resp, "LinkedIn image status")
            if attempt + 1 < self.IMAGE_POLL_ATTEMPTS:
                time.sleep(self.IMAGE_POLL_INTERVAL_SECONDS)
        raise RetryablePublishError("LinkedIn is still processing a photo; will retry.")
