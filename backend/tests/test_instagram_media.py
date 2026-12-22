"""Reading a video's size and length, and the JPEG copies Instagram needs."""
import io
import struct
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from app.core.exceptions import PermanentPublishError
from app.services.publishing.meta_photos import sendable_key, to_jpeg
from app.services.video_info import video_info


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, kind) + body


def track(width: int, height: int, turned: bool, version: int = 0) -> bytes:
    matrix = (0, 0x10000, 0, -0x10000, 0, 0, 0, 0, 0x40000000) if turned else (0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    head = bytes([version, 0, 0, 0]) + bytes(32 if version else 20) + bytes(16)
    return box(b"trak", box(b"tkhd", head + struct.pack(">9i", *matrix) + struct.pack(">II", width << 16, height << 16)))


def movie(seconds=12.5, width=1920, height=1080, turned=False, version=0, moov_last=False) -> bytes:
    if version:
        mvhd = bytes([1, 0, 0, 0]) + bytes(16) + struct.pack(">IQ", 1000, int(seconds * 1000)) + bytes(80)
    else:
        mvhd = bytes(12) + struct.pack(">II", 1000, int(seconds * 1000)) + bytes(80)
    moov = box(b"moov", box(b"mvhd", mvhd) + track(0, 0, False, version) + track(width, height, turned, version))
    ftyp, mdat = box(b"ftyp", b"isom" + bytes(4) + b"isommp42"), box(b"mdat", bytes(64))
    return ftyp + (mdat + moov if moov_last else moov + mdat)


@pytest.mark.parametrize("version", [0, 1])
@pytest.mark.parametrize("moov_last", [False, True])
def test_length_and_size(version, moov_last):
    assert video_info(movie(version=version, moov_last=moov_last)) == {
        "duration_seconds": 12.5, "width": 1920, "height": 1080}


def test_phone_video_filmed_upright_is_portrait():
    info = video_info(movie(turned=True))
    assert (info["width"], info["height"]) == (1080, 1920)


@pytest.mark.parametrize("data", [b"", b"not a video", movie()[:70], bytes(200), struct.pack(">I4sQ", 1, b"moov", 2)])
def test_unreadable_video_gives_nothing_and_never_fails(data):
    assert "width" not in video_info(data)


# ── JPEG copies ───────────────────────────────────────────────────────
class Store:
    def __init__(self, data: bytes):
        self.files, self.reads = {"media/x.png": data}, 0

    def read(self, key):
        self.reads += 1
        return self.files[key]

    def save(self, key, data):
        self.files[key] = data


def png(mode="RGBA", size=(40, 30), color=(0, 0, 0, 0)) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, format="PNG")
    return out.getvalue()


def row(**kw):
    return NS(**{"storage_key": "media/x.png", "media_type": "image", "meta": {"mime": "image/png"}, **kw})


def test_png_gets_one_jpeg_copy_on_white():
    store, media = Store(png()), row()
    key = sendable_key(media, store, "instagram")
    img = Image.open(io.BytesIO(store.files[key]))
    assert img.format == "JPEG" and img.size == (40, 30) and min(img.getpixel((5, 5))) > 250   # not black
    assert sendable_key(media, store, "instagram") == key and store.reads == 1   # reused on a retry

    from app.services.storage import stored_keys
    assert key in stored_keys(media)   # deleted with the photo


def test_huge_photo_is_made_smaller():
    img = Image.open(io.BytesIO(to_jpeg(png("RGB", (6000, 3000), (200, 10, 10)))))
    assert img.size == (2160, 1080)


def test_files_instagram_accepts_are_sent_as_they_are():
    store = Store(b"")
    for media in (row(meta={"mime": "image/jpeg", "file_size": 100}), row(media_type="video", meta={"mime": "video/mp4"}), row(meta=None)):
        assert sendable_key(media, store, "instagram") == "media/x.png"
    assert store.reads == 0
    with pytest.raises(PermanentPublishError):   # too large, so it is opened; and it's damaged
        sendable_key(row(meta={"mime": "image/jpeg", "file_size": 9 * 1024 * 1024}), store, "instagram")


def test_facebook_takes_png_and_gif_but_not_webp():
    store = Store(png())
    for mime in ("image/jpeg", "image/png", "image/gif"):
        assert sendable_key(row(meta={"mime": mime, "file_size": 100}), store, "facebook") == "media/x.png"
    # Already has a copy for Instagram: Facebook still gets the original it accepts.
    assert sendable_key(row(meta={"mime": "image/png", "instagram_key": "copy"}), store, "facebook") == "media/x.png"
    assert sendable_key(row(meta={"mime": "image/webp"}), store, "facebook").endswith("-instagram.jpg")
    assert sendable_key(row(meta={"mime": "image/png", "file_size": 11 * 1024 * 1024}), store, "facebook").endswith(".jpg")
