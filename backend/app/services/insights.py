"""Reading a published post's numbers back from the platform.

One function per platform; each maps the platform's names onto ours in ONE
place, because Meta renames these often. A number the platform doesn't give
stays None, and the screens say "not available", never zero.

Names read in Meta's documents on 2026-12-24:
- Instagram: views, reach, likes, comments, shares, saved. Stories have only
  views, reach and shares, for 24 hours, and none below five viewers.
- Facebook: post_media_view and post_total_media_view_unique replaced
  post_impressions and post_impressions_unique (switched off by Meta).
  Likes and comments come from the insights too: the post's own `reactions` and
  `comments` fields need pages_read_user_content, which we don't ask for.

LinkedIn needs a permission we don't have, and X charges for every read, so
neither is read. First run against the real Meta API on 2026-12-29.
"""
import hashlib
import logging
from typing import Any

import httpx

from app.config import settings
from app.models.enums import SocialPlatform
from app.services.meta_oauth import graph_url, meta_auth_params

logger = logging.getLogger(__name__)

METRICS = ("views", "reach", "likes", "comments", "shares", "saves", "clicks")
SUPPORTED = (SocialPlatform.FACEBOOK, SocialPlatform.INSTAGRAM)

_INSTAGRAM = {"views": "views", "reach": "reach", "likes": "likes", "comments": "comments",
              "shares": "shares", "saved": "saves"}
_INSTAGRAM_STORY = {"views": "views", "reach": "reach", "shares": "shares"}
_FACEBOOK = {"post_media_view": "views", "post_total_media_view_unique": "reach", "post_clicks": "clicks"}


class InsightsError(Exception):
    """kind: permission | auth | limited | transient | gone | too_few | refused"""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def _kind(status: int, code: Any, subcode: Any) -> str:
    if code in (190, 102):
        return "auth"
    if code in (4, 17, 32, 341, 613) or status == 429:
        return "limited"
    if code == 10 or (isinstance(code, int) and 200 <= code <= 299):
        return "permission"
    if code in (1, 2) or status >= 500:
        return "transient"
    if code == 100 and subcode == 33:      # deleted on the platform, or no longer visible to us
        return "gone"
    return "refused"


def _get(client: httpx.Client, path: str, params: dict, auth: dict) -> dict:
    try:
        resp = client.get(graph_url(path), params={**params, **auth})
    except httpx.RequestError as exc:
        # Never the exception's text: its URL carries the access token.
        logger.info("[Insights] no answer: %s", type(exc).__name__)
        raise InsightsError("transient") from None
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code == 200 and isinstance(body, dict):
        return body
    err = (body.get("error") if isinstance(body, dict) else None) or {}
    kind = _kind(resp.status_code, err.get("code"), err.get("error_subcode"))
    if kind == "refused":
        logger.warning("[Insights] refused: HTTP %s code=%s", resp.status_code, err.get("code"))
    raise InsightsError(kind)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _named(body: dict, names: dict[str, str]) -> dict[str, int | None]:
    """{"data": [{"name", "values": [{"value"}]} or {"name", "total_value": {"value"}}]}"""
    found: dict[str, int | None] = {}
    for row in body.get("data") or []:
        ours = names.get(row.get("name"))
        if ours is None:
            continue
        values = row.get("values") or [row.get("total_value") or {}]
        found[ours] = _count(values[-1].get("value"))
    return found


def _instagram(client, post_id: str, auth: dict, post_format: str) -> dict:
    names = _INSTAGRAM_STORY if post_format == "story" else _INSTAGRAM
    try:
        return _named(_get(client, f"/{post_id}/insights", {"metric": ",".join(names)}, auth), names)
    except InsightsError as exc:
        # The same code means "no permission" and "a Story with fewer than five viewers".
        if exc.kind == "permission" and post_format == "story":
            raise InsightsError("too_few") from None
        raise


def _breakdown(body: dict, known: tuple[str, ...] = ()) -> dict[str, int] | None:
    """A number split by kind: {"like": 3, "love": 1}. Empty means nobody did.
    None when it isn't there, or has none of the `known` kinds: Meta renamed them."""
    rows = body.get("data") or [{}]
    value = ((rows[0].get("values") or [{}])[-1]).get("value")
    if value in ({}, []):
        return {}
    if not isinstance(value, dict) or any(_count(v) is None for v in value.values()):
        return None
    if known and not set(known) & set(value):
        logger.warning("[Insights] unknown kinds: %s", sorted(value))
        return None
    return value


def _reactions(body: dict) -> dict:
    kinds = _breakdown(body)
    return {"likes": None if kinds is None else sum(kinds.values())}


def _comments(body: dict) -> dict:
    kinds = _breakdown(body, ("like", "comment", "share"))
    return {"comments": None if kinds is None else kinds.get("comment", 0)}


def _facebook(client, post_id: str, auth: dict, page_id: str | None) -> dict:
    if "_" not in post_id and page_id:     # a video upload answers with the video's own id
        post_id = f"{page_id}_{post_id}"
    insights = f"/{post_id}/insights"
    numbers = _named(_get(client, insights, {"metric": ",".join(_FACEBOOK), "period": "lifetime"}, auth), _FACEBOOK)
    # Asked one by one: a refusal of one must not lose the others, nor the views.
    for path, params, read in (
        (insights, {"metric": "post_reactions_by_type_total", "period": "lifetime"}, _reactions),
        (insights, {"metric": "post_activity_by_action_type", "period": "lifetime"}, _comments),
        # Left out when nobody shared it.
        (f"/{post_id}", {"fields": "shares"}, lambda b: {"shares": _count((b.get("shares") or {}).get("count", 0))}),
    ):
        try:
            numbers.update(read(_get(client, path, params, auth)))
        except InsightsError as exc:
            if exc.kind in ("auth", "limited", "transient"):
                raise
    return numbers


def _practice(platform: SocialPlatform, post_id: str, post_format: str, age_hours: float) -> dict:
    """Steady made-up numbers for test accounts: they grow with the post's age."""
    seed = int(hashlib.sha256(post_id.encode()).hexdigest()[:8], 16)
    views = int((300 + seed % 2200) * min(1.0, 0.25 + age_hours / 240))
    numbers: dict[str, int | None] = {"views": views, "reach": int(views * 0.8), "shares": views // 90}
    if post_format != "story":
        numbers |= {"likes": views // 18, "comments": views // 140}
        numbers["saves" if platform == SocialPlatform.INSTAGRAM else "clicks"] = views // 60
    return numbers


def fetch(platform: SocialPlatform, *, post_id: str, access_token: str, account_metadata: dict,
          post_format: str = "feed", age_hours: float = 0) -> dict[str, int | None]:
    """The post's numbers now, with every name in METRICS present."""
    if access_token.startswith("mock-"):
        if settings.is_production:         # never show a customer invented numbers
            raise InsightsError("refused")
        found = _practice(platform, post_id, post_format, age_hours)
    else:
        auth = meta_auth_params(access_token)
        with httpx.Client(timeout=20.0) as client:
            if platform == SocialPlatform.INSTAGRAM:
                found = _instagram(client, post_id, auth, post_format)
            elif platform == SocialPlatform.FACEBOOK:
                found = _facebook(client, post_id, auth, account_metadata.get("page_id"))
            else:
                raise InsightsError("refused")
    if all(v is None for v in found.values()):
        raise InsightsError("refused")
    return {m: found.get(m) for m in METRICS}
