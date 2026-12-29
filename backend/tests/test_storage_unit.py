"""S3 storage: what is sent to the bucket, and the photo links handed out.
No network: the upload client is a fake, and links are only signed."""
import datetime as real_datetime
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import boto3
import botocore.auth
import pytest

from app.config import settings
from app.core.constants import ALLOWED_IMAGE_EXTENSIONS, ALLOWED_VIDEO_EXTENSIONS
from app.services import storage as storage_module
from app.services.storage import _CONTENT_TYPES, S3Storage, display_key, stored_keys


class FakeClient:
    def __init__(self):
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


@pytest.fixture()
def storage():
    s = S3Storage.__new__(S3Storage)  # skip __init__: no boto3 client needed
    s._client, s._bucket = FakeClient(), "test-bucket"
    return s


@pytest.mark.parametrize("key, expected", [
    ("media/a.jpg", "image/jpeg"),
    ("media/a.JPEG", "image/jpeg"),
    ("media/a.webp", "image/webp"),
    ("media/a.mov", "video/quicktime"),
    ("media/no-extension", "application/octet-stream"),
])
def test_upload_says_what_the_file_is_and_keeps_it_private(storage, key, expected):
    storage.save(key, b"data")
    assert storage._client.puts == [
        {"Bucket": "test-bucket", "Key": key, "Body": b"data", "ACL": "private", "ContentType": expected,
         "CacheControl": "private, max-age=31536000, immutable"}]


def test_every_uploadable_extension_has_a_content_type():
    assert ALLOWED_IMAGE_EXTENSIONS | ALLOWED_VIDEO_EXTENSIONS <= set(_CONTENT_TYPES)


# ── Photo links for the app's screens ───────────────────────────────────
WINDOW = 6 * 3600


@pytest.fixture()
def signer(monkeypatch):
    """A real boto3 client (signing needs no network) with made-up keys."""
    monkeypatch.setattr(settings, "S3_DISPLAY_LINK_WINDOW_SECONDS", WINDOW)
    s = S3Storage.__new__(S3Storage)
    s._client = boto3.client("s3", region_name="us-east-005", endpoint_url="https://s3.us-east-005.backblazeb2.com",
                             aws_access_key_id="test-key", aws_secret_access_key="test-secret")
    s._bucket = "test-bucket"
    return s


def at(monkeypatch, seconds: float) -> None:
    monkeypatch.setattr(storage_module.time, "time", lambda: seconds)


def test_display_link_stays_the_same_within_a_window(signer, monkeypatch):
    start = 1_800_000_000 // WINDOW * WINDOW
    at(monkeypatch, start + 10)
    first = signer.display_url("media/a.jpg")
    at(monkeypatch, start + WINDOW - 1)
    assert signer.display_url("media/a.jpg") == first  # same link: the browser reuses the photo
    at(monkeypatch, start + WINDOW)
    assert signer.display_url("media/a.jpg") != first  # a new window signs anew


def test_a_link_is_signed_once_per_window(signer, monkeypatch):
    signed, real = [], signer._presign_at
    signer._presign_at = lambda key, at_, expires: signed.append((key, at_)) or real(key, at_, expires)
    start = 1_800_000_000 // WINDOW * WINDOW
    for second in (1, 2, 3):
        at(monkeypatch, start + second)
        signer.display_url("media/a.jpg"), signer.display_url("media/b.jpg")
    assert len(signed) == 2
    at(monkeypatch, start + WINDOW)
    signer.display_url("media/a.jpg")
    assert len(signed) == 3


def test_display_link_lasts_two_windows_from_the_window_start(signer, monkeypatch):
    start = 1_800_000_000 // WINDOW * WINDOW
    at(monkeypatch, start + WINDOW - 1)  # handed out at the very end of a window
    query = parse_qs(urlparse(signer.display_url("media/a.jpg")).query)
    signed = real_datetime.datetime.strptime(query["X-Amz-Date"][0], "%Y%m%dT%H%M%SZ")
    assert signed.replace(tzinfo=real_datetime.timezone.utc).timestamp() == start
    assert int(query["X-Amz-Expires"][0]) == 2 * WINDOW  # still a full window left


def test_display_link_is_exactly_what_boto3_signs_at_that_moment(signer, monkeypatch):
    start = 1_800_000_000 // WINDOW * WINDOW
    at(monkeypatch, start + 123)
    ours = signer.display_url("media/a b.jpg")

    class Frozen(real_datetime.datetime):
        @classmethod
        def utcnow(cls):
            return real_datetime.datetime.fromtimestamp(start, real_datetime.timezone.utc).replace(tzinfo=None)

    with mock.patch.object(botocore.auth.datetime, "datetime", Frozen):
        theirs = signer._client.generate_presigned_url(
            "get_object", Params={"Bucket": "test-bucket", "Key": "media/a b.jpg"}, ExpiresIn=2 * WINDOW)
    assert ours == theirs


def test_publish_link_is_still_fresh_and_short(signer):
    query = parse_qs(urlparse(signer.publish_url("media/a.jpg")).query)
    assert int(query["X-Amz-Expires"][0]) == settings.S3_PRESIGN_EXPIRY_SECONDS


def test_screens_show_the_small_copy_and_deleting_takes_both_files():
    with_copy = SimpleNamespace(storage_key="media/a.jpg", meta={"display_key": "media/a-display.jpg"})
    without = SimpleNamespace(storage_key="media/b.png", meta={})
    assert display_key(with_copy) == "media/a-display.jpg"
    assert display_key(without) == "media/b.png"
    assert stored_keys(with_copy) == ["media/a.jpg", "media/a-display.jpg"]
    assert stored_keys(without) == ["media/b.png"]


def test_logo_link_comes_from_the_stored_file_when_there_is_one(monkeypatch):
    from app.services.storage import brand_logo_url

    monkeypatch.setattr(storage_module, "get_storage", lambda: SimpleNamespace(display_url=lambda k: f"signed:{k}"))
    uploaded = SimpleNamespace(logo_url="https://old-expired-link", brand_guidelines={"_logo_storage_key": "brands/1/l.png"})
    typed = SimpleNamespace(logo_url="https://cdn.example.com/l.png", brand_guidelines={})
    none = SimpleNamespace(logo_url=None, brand_guidelines=None)
    assert brand_logo_url(uploaded) == "signed:brands/1/l.png"
    assert brand_logo_url(typed) == "https://cdn.example.com/l.png"
    assert brand_logo_url(none) is None
