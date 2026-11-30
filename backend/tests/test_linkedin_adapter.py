"""LinkedIn photo posts against a fake LinkedIn (no network, no database)."""
import json

import httpx
import pytest

from app.config import settings
from app.core.exceptions import PermanentPublishError, RetryablePublishError, UnknownOutcomePublishError
from app.services.publishing import linkedin
from app.services.publishing.base import MediaItem
from app.services.publishing.linkedin import LinkedInAdapter, escape_little_text

ORG = "urn:li:organization:42"
PHOTO_BYTES = b"\xff\xd8\xff fake jpeg"


class FakeLinkedIn:
    """Answers the calls the adapter makes and records them."""

    def __init__(self, *, post_status=201, image_statuses=("AVAILABLE",), init_status=200, put_status=201):
        self.calls: list[httpx.Request] = []
        self.post_status = post_status
        self.image_statuses = list(image_statuses)
        self.init_status = init_status
        self.put_status = put_status
        self.uploads = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url.startswith("https://storage.example/"):
            return httpx.Response(200, content=PHOTO_BYTES)
        if "action=initializeUpload" in url:
            if self.init_status != 200:
                return httpx.Response(self.init_status, json={"message": "nope"})
            self.uploads += 1
            n = self.uploads
            return httpx.Response(200, json={"value": {
                "uploadUrl": f"https://upload.linkedin.example/{n}", "image": f"urn:li:image:IMG{n}",
                "uploadUrlExpiresAt": 0}})
        if url.startswith("https://upload.linkedin.example/"):
            return httpx.Response(self.put_status)
        if "/rest/images/" in url:
            status = self.image_statuses.pop(0) if len(self.image_statuses) > 1 else self.image_statuses[0]
            return httpx.Response(200, json={"status": status})
        if url.endswith("/rest/posts"):
            if self.post_status == 201:
                return httpx.Response(201, headers={"x-restli-id": "urn:li:share:777"})
            return httpx.Response(self.post_status, json={"message": "LinkedIn error"})
        raise AssertionError(f"unexpected call {request.method} {url}")

    def posts_body(self) -> dict:
        (req,) = [c for c in self.calls if str(c.url).endswith("/rest/posts")]
        return json.loads(req.content)

    def requests_to(self, prefix: str) -> list[httpx.Request]:
        return [c for c in self.calls if str(c.url).startswith(prefix)]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeLinkedIn()
    install(monkeypatch, fake)
    return fake


def install(monkeypatch, fake):
    real_client = httpx.Client
    monkeypatch.setattr(linkedin.httpx, "Client",
                        lambda *a, **kw: real_client(transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(LinkedInAdapter, "IMAGE_POLL_INTERVAL_SECONDS", 0)


def photo(n: int, alt: str | None = None) -> MediaItem:
    return MediaItem(url=f"https://storage.example/{n}.jpg?sig=abc", mime="image/jpeg", alt_text=alt)


def publish(media: list[MediaItem], caption="Hello LinkedIn", **kw):
    return LinkedInAdapter().publish(
        caption=caption, media_urls=[m.url for m in media], access_token="real-token",
        account_metadata={"author_urn": ORG}, media=media, **kw)


# ── Success paths ─────────────────────────────────────────────────────
def test_text_post_uses_the_posts_api(fake):
    result = publish([], hashtags=["launch"], cta="Read more")

    body = fake.posts_body()
    assert body["author"] == ORG
    assert body["lifecycleState"] == "PUBLISHED" and body["visibility"] == "PUBLIC"
    assert body["distribution"]["feedDistribution"] == "MAIN_FEED"
    assert "content" not in body
    assert "#launch" in body["commentary"]  # hashtag left as a hashtag
    assert result["platform_post_id"] == "urn:li:share:777"
    assert result["url"] == "https://www.linkedin.com/feed/update/urn:li:share:777"
    assert result["image_count"] == 0

    (req,) = fake.requests_to("https://api.linkedin.com/rest/posts")
    assert req.headers["LinkedIn-Version"] == settings.LINKEDIN_API_VERSION
    assert req.headers["X-Restli-Protocol-Version"] == "2.0.0"
    assert req.headers["Authorization"] == "Bearer real-token"


def test_one_photo_is_uploaded_then_attached(fake):
    result = publish([photo(1, alt="Our new office")])

    (init,) = [c for c in fake.calls if "initializeUpload" in str(c.url)]
    assert json.loads(init.content) == {"initializeUploadRequest": {"owner": ORG}}
    (put,) = fake.requests_to("https://upload.linkedin.example/")
    assert put.method == "PUT" and put.content == PHOTO_BYTES
    assert put.headers["Authorization"] == "Bearer real-token"
    assert put.headers["Content-Type"] == "image/jpeg"

    assert fake.posts_body()["content"] == {"media": {"id": "urn:li:image:IMG1", "altText": "Our new office"}}
    assert result["image_count"] == 1


def test_several_photos_become_a_multi_image_post_in_order(fake):
    publish([photo(1), photo(2, alt="Team"), photo(3)])

    images = fake.posts_body()["content"]["multiImage"]["images"]
    assert images == [{"id": "urn:li:image:IMG1"}, {"id": "urn:li:image:IMG2", "altText": "Team"},
                      {"id": "urn:li:image:IMG3"}]


def test_storage_download_never_carries_the_linkedin_token(fake):
    publish([photo(1)])
    (download,) = fake.requests_to("https://storage.example/")
    assert "Authorization" not in download.headers


def test_waits_while_linkedin_processes_the_photo(monkeypatch):
    fake = FakeLinkedIn(image_statuses=("PROCESSING", "PROCESSING", "AVAILABLE"))
    install(monkeypatch, fake)
    publish([photo(1)])
    assert len(fake.requests_to("https://api.linkedin.com/rest/images/")) == 3


# ── Failures before the post exists: safe to retry or stop ─────────────
def test_photo_still_processing_is_retried_without_posting(monkeypatch):
    fake = FakeLinkedIn(image_statuses=("PROCESSING",))
    install(monkeypatch, fake)
    with pytest.raises(RetryablePublishError):
        publish([photo(1)])
    assert not fake.requests_to("https://api.linkedin.com/rest/posts")


def test_photo_processing_failed_is_permanent(monkeypatch):
    fake = FakeLinkedIn(image_statuses=("PROCESSING_FAILED",))
    install(monkeypatch, fake)
    with pytest.raises(PermanentPublishError, match="could not process"):
        publish([photo(1)])
    assert not fake.requests_to("https://api.linkedin.com/rest/posts")


@pytest.mark.parametrize("status, error", [
    (429, RetryablePublishError), (503, RetryablePublishError),
    (401, PermanentPublishError), (403, PermanentPublishError),
])
def test_upload_setup_errors_never_count_as_unknown_outcome(monkeypatch, status, error):
    fake = FakeLinkedIn(init_status=status)
    install(monkeypatch, fake)
    with pytest.raises(error):
        publish([photo(1)])
    assert not fake.requests_to("https://api.linkedin.com/rest/posts")


def test_video_and_webp_are_refused_before_any_call(fake):
    with pytest.raises(PermanentPublishError, match="video"):
        publish([MediaItem(url="https://storage.example/v.mp4", kind="video", mime="video/mp4")])
    with pytest.raises(PermanentPublishError, match="WEBP"):
        publish([MediaItem(url="https://storage.example/p.webp", mime="image/webp")])
    assert fake.calls == []


def test_local_storage_path_is_a_clear_permanent_error(fake):
    with pytest.raises(PermanentPublishError, match="STORAGE_BACKEND"):
        publish([MediaItem(url="/static/uploads/media/a.jpg", mime="image/jpeg")])


# ── The post call itself: never publish twice ─────────────────────────
def test_server_error_on_the_post_call_is_an_unknown_outcome(monkeypatch):
    fake = FakeLinkedIn(post_status=500)
    install(monkeypatch, fake)
    with pytest.raises(UnknownOutcomePublishError):
        publish([photo(1)])


def test_dropped_connection_on_the_post_call_is_an_unknown_outcome(monkeypatch):
    fake = FakeLinkedIn()

    def handler(request):
        if str(request.url).endswith("/rest/posts"):
            raise httpx.ReadTimeout("dropped", request=request)
        return fake(request)

    install(monkeypatch, handler)
    with pytest.raises(UnknownOutcomePublishError):
        publish([photo(1)])


def test_dropped_connection_while_uploading_is_retried(monkeypatch):
    fake = FakeLinkedIn()

    def handler(request):
        if str(request.url).startswith("https://upload.linkedin.example/"):
            raise httpx.ConnectError("reset", request=request)
        return fake(request)

    install(monkeypatch, handler)
    with pytest.raises(RetryablePublishError):
        publish([photo(1)])
    assert not fake.requests_to("https://api.linkedin.com/rest/posts")


# ── Text escaping ─────────────────────────────────────────────────────
@pytest.mark.parametrize("raw, escaped", [
    ("Save 20% (today only)", "Save 20% \\(today only\\)"),
    ("Email us @ hello", "Email us \\@ hello"),
    ("#launch day", "#launch day"),
    ("C# and # alone", "C\\# and \\# alone"),
    ("a_b *c* ~d~ [e] {f} <g> |h| \\i", "a\\_b \\*c\\* \\~d\\~ \\[e\\] \\{f\\} \\<g\\> \\|h\\| \\\\i"),
    ("🔗 Read more", "🔗 Read more"),
])
def test_escape_little_text(raw, escaped):
    assert escape_little_text(raw) == escaped
