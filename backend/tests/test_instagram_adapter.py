"""Instagram formats against a fake Graph API: photo, carousel, Reel, Story."""
import re

import httpx
import pytest

from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.publishing.base import MediaItem, PublishProgress
from app.services.publishing.instagram import InstagramAdapter

JPG = MediaItem(url="https://cdn/a.jpg", mime="image/jpeg", width=1080, height=1080, alt_text="Cake")
JPG2 = MediaItem(url="https://cdn/b.jpg", mime="image/jpeg", width=1080, height=1350)
CLIP = MediaItem(url="https://cdn/v.mp4", kind="video", mime="video/mp4", width=1080, height=1920, duration_seconds=12.0)


class FakeMeta:
    """Answers like graph.facebook.com. `statuses`: container id → answers in turn (default FINISHED)."""

    def __init__(self):
        self.containers, self.published, self.calls = [], [], []
        self.statuses: dict[str, list[str]] = {}
        self.usage = (3, 100)
        self.fail: dict[str, object] = {}   # step → httpx.Response or exception

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = re.sub(r"^/v[\d.]+", "", request.url.path)
        form = dict(httpx.QueryParams(request.content.decode()))
        step = ("limit" if path.endswith("content_publishing_limit") else "publish" if path.endswith("media_publish")
                else "create" if path.endswith("/media") else "permalink" if path == "/POST1" else "status")
        self.calls.append(step)
        planned = self.fail.get(step)
        if isinstance(planned, Exception):
            raise planned
        if planned is not None:
            return planned
        if step == "limit":
            used, total = self.usage
            return httpx.Response(200, json={"data": [{"quota_usage": used, "config": {"quota_total": total}}]})
        if step == "create":
            form.pop("access_token", None), form.pop("appsecret_proof", None)
            self.containers.append(form)
            return httpx.Response(200, json={"id": f"C{len(self.containers)}"})
        if step == "publish":
            self.published.append(form["creation_id"])
            return httpx.Response(200, json={"id": "POST1"})
        if step == "permalink":
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/xyz/"})
        answers = self.statuses.get(path.strip("/"), [])
        return httpx.Response(200, json={"status_code": answers.pop(0) if answers else "FINISHED"})


@pytest.fixture()
def meta(monkeypatch):
    fake, real = FakeMeta(), httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    monkeypatch.setattr(InstagramAdapter, "POLL_INTERVAL_SECONDS", 0)
    return fake


def publish(items, post_format="feed", progress=None, caption="Hello"):
    return InstagramAdapter().publish(caption, [m.url for m in items], "real-token", {"ig_user_id": "9"},
                                      media=items, post_format=post_format, progress=progress)


# ── What Meta is sent ─────────────────────────────────────────────────
def test_single_photo(meta):
    result = publish([JPG])
    assert meta.containers == [{"image_url": JPG.url, "alt_text": "Cake", "caption": "Hello"}]
    assert result["platform_post_id"] == "POST1" and result["url"] == "https://www.instagram.com/reel/xyz/"
    assert meta.published == ["C1"]


def test_carousel_children_in_order_then_one_parent(meta):
    publish([JPG2, CLIP, JPG])
    assert meta.containers == [
        {"image_url": JPG2.url, "is_carousel_item": "true"},
        {"media_type": "VIDEO", "video_url": CLIP.url, "is_carousel_item": "true"},
        {"image_url": JPG.url, "alt_text": "Cake", "is_carousel_item": "true"},
        {"media_type": "CAROUSEL", "children": "C1,C2,C3", "caption": "Hello"},
    ]
    assert meta.published == ["C4"]   # the parent, once


def test_reel(meta):
    assert publish([CLIP], "reel")["format"] == "reel"
    assert meta.containers == [{"media_type": "REELS", "video_url": CLIP.url, "caption": "Hello"}]


def test_story_has_no_caption_or_alt_text(meta):
    publish([JPG], "story", caption="x" * 5000)   # the caption isn't sent, so its length doesn't matter
    publish([CLIP], "story")
    assert meta.containers == [{"image_url": JPG.url, "media_type": "STORIES"},
                               {"media_type": "STORIES", "video_url": CLIP.url}]


# ── Slow processing and retries ───────────────────────────────────────
def test_slow_video_is_continued_not_uploaded_again(meta):
    saved = []
    progress = PublishProgress(on_save=saved.append)
    meta.statuses["C1"] = ["IN_PROGRESS"] * InstagramAdapter.POLLS_VIDEO
    with pytest.raises(RetryablePublishError, match="still processing"):
        publish([CLIP], "reel", progress)
    assert saved[-1]["creation_id"] == "C1" and meta.published == []

    publish([CLIP], "reel", PublishProgress(saved[-1]))   # next attempt, from what the job kept
    assert len(meta.containers) == 1 and meta.published == ["C1"]


def test_carousel_continues_after_a_failed_item(meta):
    progress = PublishProgress()
    meta.statuses["C2"] = ["IN_PROGRESS"] * InstagramAdapter.POLLS_PHOTO
    with pytest.raises(RetryablePublishError):
        publish([JPG, JPG2], progress=progress)
    assert progress.data["children"] == ["C1", "C2"]
    publish([JPG, JPG2], progress=progress)
    assert len(meta.containers) == 3 and meta.containers[-1]["children"] == "C1,C2"


def test_already_published_container_is_never_published_again(meta):
    """The answer to media_publish was lost and someone pressed "try again":
    Meta says the container went out, so nothing is sent."""
    progress = PublishProgress()
    meta.fail["publish"] = httpx.ReadTimeout("dropped")
    with pytest.raises(UnknownOutcomePublishError):
        publish([JPG], progress=progress)
    assert progress.data["creation_id"] == "C1"

    meta.fail.clear()
    meta.statuses["C1"] = ["PUBLISHED"]
    result = publish([JPG], progress=progress)
    assert meta.published == [] and result["platform_post_id"] is None and result["url"] is None


def test_expired_and_old_containers_are_made_again(meta):
    progress = PublishProgress()
    meta.statuses["C1"] = ["EXPIRED"]
    with pytest.raises(RetryablePublishError, match="expired"):
        publish([JPG], progress=progress)
    assert progress.data == {}

    old = PublishProgress({"creation_id": "OLD", "started_at": "2026-01-01T00:00:00+00:00"})
    publish([JPG], progress=old)
    assert meta.published == ["C2"]


# ── A failure at each step ────────────────────────────────────────────
SERVER_DOWN = httpx.Response(502, text="<html>bad gateway</html>")
REFUSED = httpx.Response(400, json={"error": {"code": 100, "message": "Bad picture"}})


@pytest.mark.parametrize("step, answer, expected", [
    ("create", SERVER_DOWN, RetryablePublishError),
    ("create", REFUSED, PermanentPublishError),
    ("create", httpx.ReadTimeout("slow"), RetryablePublishError),
    ("status", SERVER_DOWN, RetryablePublishError),
    ("status", httpx.ConnectError("down"), RetryablePublishError),
    ("publish", REFUSED, PermanentPublishError),
    ("publish", SERVER_DOWN, UnknownOutcomePublishError),
    ("publish", httpx.ReadTimeout("dropped"), UnknownOutcomePublishError),
    ("publish", httpx.ConnectError("dropped"), UnknownOutcomePublishError),
])
@pytest.mark.parametrize("items, post_format", [([JPG], "feed"), ([JPG, JPG2], "feed"), ([CLIP], "reel"), ([JPG], "story")])
def test_failure_at_each_step(meta, step, answer, expected, items, post_format):
    meta.fail[step] = answer
    with pytest.raises(expected):
        publish(items, post_format)
    if step != "publish":
        assert "publish" not in meta.calls


def test_processing_error_is_final_and_forgets_the_containers(meta):
    progress = PublishProgress()
    meta.statuses["C1"] = ["ERROR"]
    with pytest.raises(PermanentPublishError, match="could not process"):
        publish([CLIP], "reel", progress)
    assert progress.data == {}


def test_a_live_post_never_fails_on_its_link(meta):
    meta.fail["permalink"] = httpx.ReadTimeout("slow")
    result = publish([JPG])
    assert result["platform_post_id"] == "POST1" and result["url"] is None


def test_daily_limit(meta):
    meta.usage = (100, 100)
    with pytest.raises(PermanentPublishError, match="100 posts"):
        publish([JPG])
    assert meta.containers == []
    meta.fail["limit"] = SERVER_DOWN   # the question failing must not stop the post
    assert publish([JPG])["platform_post_id"] == "POST1"


# ── The check before publishing ───────────────────────────────────────
def problems(items, post_format="feed"):
    return " ".join(InstagramAdapter().validate_media([m.url for m in items], items, post_format))


def clip(**kw):
    return MediaItem(**{"url": "v", "kind": "video", "mime": "video/mp4", "duration_seconds": 12.0, **kw})


@pytest.mark.parametrize("items, post_format, words", [
    ([], "feed", "at least one image"),
    ([CLIP], "feed", "Choose Reel"),
    ([JPG] * 11, "feed", "at most 10"),
    ([JPG, clip(mime="video/webm")], "feed", "MP4 or MOV"),
    ([MediaItem(url="g", mime="image/gif")], "feed", "GIF"),
    ([MediaItem(url="t", width=1080, height=1920)], "feed", "too tall"),
    ([MediaItem(url="w", width=2000, height=500)], "feed", "too wide"),
    ([JPG], "reel", "exactly one video"),
    ([CLIP, JPG], "reel", "exactly one video"),
    ([clip(duration_seconds=1.5)], "reel", "at least 3 seconds"),
    ([clip(duration_seconds=1000)], "reel", "at most 15 minutes long; this one is 16:40"),
    ([JPG, JPG2], "story", "one photo or one video"),
    ([clip(duration_seconds=75)], "story", "at most 60 seconds"),
    ([], "story", "at least one image"),
])
def test_refused_before_publishing(items, post_format, words):
    assert words in problems(items, post_format)


@pytest.mark.parametrize("items, post_format", [
    ([JPG], "feed"), ([JPG, CLIP], "feed"), ([CLIP], "reel"), ([JPG], "story"), ([CLIP], "story"),
    ([MediaItem(url="t", width=1080, height=1920)], "story"),
    ([clip(duration_seconds=None, mime=None)], "reel"),   # uploaded before lengths were kept
])
def test_accepted(items, post_format):
    assert problems(items, post_format) == ""


def test_warnings():
    ig = InstagramAdapter()
    assert "no caption" in ig.media_warnings([JPG], "story")[0]
    assert "crops" in ig.media_warnings([JPG, JPG2])[0]
    assert ig.media_warnings([JPG, JPG]) == [] and ig.media_warnings([JPG]) == []
