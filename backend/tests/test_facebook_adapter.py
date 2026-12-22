"""Facebook posts against a fake Graph API: text, photo, several photos, video."""
import json
import re

import httpx
import pytest

from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.publishing.base import MediaItem, PublishProgress
from app.services.publishing.facebook import FacebookAdapter

A = MediaItem(url="https://cdn/a.jpg", mime="image/jpeg", alt_text="Cake")
B = MediaItem(url="https://cdn/b.png", mime="image/png")
C = MediaItem(url="https://cdn/c.jpg", mime="image/jpeg")
CLIP = MediaItem(url="https://cdn/v.mp4", kind="video", mime="video/mp4")


class FakePage:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[int, object] = {}   # number of the call (from 1) → response or exception

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = re.sub(r"^/v[\d.]+/9/", "", request.url.path)
        form = dict(httpx.QueryParams(request.content.decode()))
        form.pop("access_token"), form.pop("appsecret_proof", None)
        self.calls.append((path, form))
        n = len(self.calls)
        if isinstance(self.fail.get(n), Exception):
            raise self.fail[n]
        if n in self.fail:
            return self.fail[n]
        if path == "photos":
            return httpx.Response(200, json={"id": f"P{n}"} if form.get("published") == "false" else {"id": f"P{n}", "post_id": f"9_{n}"})
        return httpx.Response(200, json={"id": f"9_{n}"})


@pytest.fixture()
def page(monkeypatch):
    fake, real = FakePage(), httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    return fake


def publish(items, progress=None):
    return FacebookAdapter().publish("Hello", [m.url for m in items], "real-token", {"page_id": "9"},
                                     media=items, progress=progress)


def test_text_photo_and_video_are_one_call_each(page):
    assert publish([])["platform_post_id"] == "9_1"
    assert publish([A])["url"] == "https://www.facebook.com/9_2"
    publish([CLIP])
    assert page.calls == [
        ("feed", {"message": "Hello"}),
        ("photos", {"url": A.url, "alt_text_custom": "Cake", "caption": "Hello"}),
        ("videos", {"file_url": CLIP.url, "description": "Hello"}),
    ]


def test_several_photos_are_uploaded_hidden_then_posted_together_in_order(page):
    publish([A, B, C])
    assert page.calls[:3] == [
        ("photos", {"url": A.url, "alt_text_custom": "Cake", "published": "false"}),
        ("photos", {"url": B.url, "published": "false"}),
        ("photos", {"url": C.url, "published": "false"}),
    ]
    path, form = page.calls[3]
    assert path == "feed" and form.pop("message") == "Hello"
    assert {k: json.loads(v) for k, v in form.items()} == {
        f"attached_media[{i}]": {"media_fbid": f"P{i + 1}"} for i in range(3)}


DOWN = httpx.Response(502, text="<html>")
REFUSED = httpx.Response(400, json={"error": {"code": 324, "message": "Bad picture"}})


@pytest.mark.parametrize("answer, expected", [
    (DOWN, RetryablePublishError), (httpx.ReadTimeout("slow"), RetryablePublishError),
    (REFUSED, PermanentPublishError)])
def test_failed_photo_upload_posts_nothing(page, answer, expected):
    page.fail[2] = answer
    with pytest.raises(expected):
        publish([A, B])
    assert [path for path, _ in page.calls] == ["photos", "photos"]


def test_retry_uploads_only_what_is_missing(page):
    progress = PublishProgress()
    page.fail[2] = DOWN
    with pytest.raises(RetryablePublishError):
        publish([A, B], progress)
    assert progress.data["photo_ids"] == ["P1"]
    publish([A, B], progress)
    assert [f.get("url") for _, f in page.calls] == [A.url, B.url, B.url, None]
    assert json.loads(page.calls[-1][1]["attached_media[0]"]) == {"media_fbid": "P1"}


def test_refusal_and_old_uploads_start_again(page):
    progress = PublishProgress()
    page.fail[3] = REFUSED
    with pytest.raises(PermanentPublishError):
        publish([A, B], progress)
    assert progress.data == {}
    publish([A, B], PublishProgress({"photo_ids": ["X", "Y"], "started_at": "2026-01-01T00:00:00+00:00"}))
    assert "X" not in str(page.calls)


@pytest.mark.parametrize("items", [[], [A], [A, B], [CLIP]])
@pytest.mark.parametrize("answer", [DOWN, httpx.ReadTimeout("dropped"), httpx.ConnectError("dropped")])
def test_a_lost_answer_to_the_final_call_is_never_retried(page, items, answer):
    page.fail[len(items) + 1 if len(items) > 1 else 1] = answer
    with pytest.raises(UnknownOutcomePublishError):
        publish(items)
