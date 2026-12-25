"""X posts against a fake X (no network, no database)."""
import json
from pathlib import Path

import httpx
import pytest

from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.ai import prompts
from app.services.publishing.base import MediaItem, PublishProgress
from app.services.publishing.x import XAdapter
from app.services.publishing.x_text import weighted_length

A = MediaItem(url="https://storage.example/a.jpg", mime="image/jpeg", alt_text="Cake")
B = MediaItem(url="https://storage.example/b.png", mime="image/png")
CASES = json.loads((Path(__file__).parent / "x_length_cases.json").read_text(encoding="utf-8"))


class FakeX:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []   # calls to X only
        self.fail: dict[str, object] = {}         # path → response or exception
        self.photo = b"photo"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "storage.example":
            assert "authorization" not in request.headers   # the X login stays with X
            return httpx.Response(200, content=self.photo)
        assert request.headers["authorization"] == "Bearer real-token"
        path = request.url.path
        is_json = request.headers["content-type"] == "application/json"
        self.calls.append((path, json.loads(request.content) if is_json else {}))
        answer = self.fail.get(path)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if path == "/2/media/upload":
            assert b"tweet_image" in request.content and self.photo in request.content
            return httpx.Response(200, json={"data": {"id": f"M{len(self.calls)}"}})
        return httpx.Response(201 if path == "/2/tweets" else 200, json={"data": {"id": "77"}})

    @property
    def paths(self):
        return [path for path, _ in self.calls]


@pytest.fixture()
def x(monkeypatch):
    fake, real = FakeX(), httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    return fake


def publish(items=(), caption="Hello", progress=None):
    return XAdapter().publish(caption, [m.url for m in items], "real-token", {}, media=list(items), progress=progress)


@pytest.mark.parametrize("text, length", CASES, ids=[ascii(t)[:30] for t, _ in CASES])
def test_length_is_counted_as_x_does(text, length):
    assert weighted_length(text) == length


def test_text_post(x):
    result = publish()
    assert x.calls == [("/2/tweets", {"text": "Hello"})]
    assert result["platform_post_id"] == "77" and result["url"] == "https://x.com/i/web/status/77"


def test_photos_are_uploaded_then_posted_in_order(x):
    publish([A, B])
    assert x.paths == ["/2/media/upload", "/2/media/metadata", "/2/media/upload", "/2/tweets"]
    assert x.calls[1][1] == {"id": "M1", "metadata": {"alt_text": {"text": "Cake"}}}
    assert x.calls[3][1] == {"text": "Hello", "media": {"media_ids": ["M1", "M3"]}}


def test_retry_does_not_pay_for_the_same_photo_twice(x):
    progress = PublishProgress()
    x.fail["/2/tweets"] = httpx.Response(429)
    with pytest.raises(RetryablePublishError):
        publish([B], progress=progress)
    x.fail.clear()
    publish([B], progress=progress)
    assert x.paths == ["/2/media/upload", "/2/tweets", "/2/tweets"]


@pytest.mark.parametrize("answer, expected, words", [
    (httpx.Response(500), RetryablePublishError, "500"),
    (httpx.ReadTimeout("slow"), RetryablePublishError, "timed out"),
    (httpx.Response(401), PermanentPublishError, "Reconnect"),
    (httpx.Response(402), PermanentPublishError, "no credits left"),
    (httpx.Response(403, json={"type": "https://api.x.com/2/problems/credits-depleted"}), PermanentPublishError, "no credits"),
])
def test_failed_upload_posts_nothing(x, answer, expected, words):
    x.fail["/2/media/upload"] = answer
    with pytest.raises(expected, match=words):
        publish([A])
    assert "/2/tweets" not in x.paths


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.ReadTimeout("dropped"), httpx.ConnectError("dropped")])
def test_a_lost_answer_to_the_post_is_never_retried(x, answer):
    x.fail["/2/tweets"] = answer
    with pytest.raises(UnknownOutcomePublishError):
        publish()


def test_refused_post_says_why(x):
    x.fail["/2/tweets"] = httpx.Response(403, json={"detail": "Duplicate content"})
    with pytest.raises(PermanentPublishError, match="Duplicate content"):
        publish()


def test_too_long_or_wrong_files_never_reach_x(x):
    adapter = XAdapter()
    assert adapter.validate_text("a" * 280) == []
    assert adapter.validate_text("日" * 141) == ["Text is 282 characters; the x limit is 280."]
    x.photo = b"x" * (5 * 1024 * 1024 + 1)
    for items, caption in (([], "a" * 281), ([MediaItem(url="v", kind="video")], "hi"),
                           ([MediaItem(url="g", mime="image/gif")], "hi"), ([A], "hi")):
        with pytest.raises(PermanentPublishError):
            publish(items, caption)
    assert x.calls == []


def test_ai_captions_are_not_shortened_for_x_unless_asked():
    assert prompts.character_limit([]) == 2_200
    assert prompts.character_limit(["x", "facebook"]) == 280


def test_a_long_run_of_brackets_is_counted_at_once():
    """It used to take half a minute, and froze the app for everyone."""
    import time

    from app.services.publishing.x_text import weighted_length

    started = time.monotonic()
    assert weighted_length("https://" + ")" * 60_000 + "a") == 23
    assert weighted_length("see https://a.com).") == 4 + 23 + 2
    assert time.monotonic() - started < 1
