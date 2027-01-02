"""Photo cleaning on upload: upright, no location, colour profile kept."""
import io
from pathlib import Path

import pytest
from PIL import Image

from app.api.v1.media import DISPLAY_MAX_EDGE, _display_copy, _strip_exif

ORIENTATION, GPS_IFD = 0x0112, 0x8825


def phone_photo(fmt: str, orientation: int) -> bytes:
    """A 40x20 'landscape' photo whose left half is red, saved the way phones
    do it: pixels stored turned, plus an Orientation tag and GPS data."""
    upright = Image.new("RGB", (40, 20), "blue")
    upright.paste((255, 0, 0), (0, 0, 20, 20))
    stored = {6: upright.transpose(Image.Transpose.ROTATE_90),   # camera held upright
              8: upright.transpose(Image.Transpose.ROTATE_270),
              3: upright.transpose(Image.Transpose.ROTATE_180),
              1: upright}[orientation]
    exif = Image.Exif()
    exif[ORIENTATION] = orientation
    exif[GPS_IFD] = {1: "N", 2: (18.0, 31.0, 0.0)}  # latitude: personal data
    out = io.BytesIO()
    stored.save(out, format=fmt, exif=exif.tobytes(), icc_profile=b"fake-icc-profile" if fmt == "JPEG" else None)
    return out.getvalue()


@pytest.mark.parametrize("fmt, ext", [("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")])
@pytest.mark.parametrize("orientation", [1, 3, 6, 8])
def test_photo_comes_out_upright_without_location(fmt, ext, orientation):
    img = Image.open(io.BytesIO(_strip_exif(phone_photo(fmt, orientation), ext)))

    assert img.format == fmt
    assert img.size == (40, 20)  # landscape again, whatever way it was stored
    red, _, blue = img.convert("RGB").getpixel((5, 10))
    assert red > 200 and blue < 60  # the red half is on the left, as photographed
    exif = img.getexif()
    assert ORIENTATION not in exif and GPS_IFD not in exif


def test_colour_profile_is_kept():
    img = Image.open(io.BytesIO(_strip_exif(phone_photo("JPEG", 6), "image/jpeg")))
    assert img.info.get("icc_profile") == b"fake-icc-profile"


def test_gif_is_left_alone():
    out = io.BytesIO()
    Image.new("P", (4, 4)).save(out, format="GIF")
    assert _strip_exif(out.getvalue(), "image/gif") == out.getvalue()


# ── Smaller copy for the app's screens ──────────────────────────────────
def photo_of(size: tuple[int, int], fmt: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(out, format=fmt)
    return out.getvalue()


@pytest.mark.parametrize("fmt, ext", [("JPEG", ".jpg"), ("PNG", ".png"), ("WEBP", ".webp")])
def test_big_photo_gets_a_smaller_copy_in_the_same_format(fmt, ext):
    small = Image.open(io.BytesIO(_display_copy(photo_of((4000, 3000), fmt), ext)))
    assert small.format == fmt
    assert small.size == (DISPLAY_MAX_EDGE, 1200)  # shape kept


def test_tall_photo_is_limited_by_its_height():
    small = Image.open(io.BytesIO(_display_copy(photo_of((1000, 3200), "JPEG"), ".jpg")))
    assert small.size == (500, DISPLAY_MAX_EDGE)


@pytest.mark.parametrize("data, ext", [
    (photo_of((DISPLAY_MAX_EDGE, 900), "JPEG"), ".jpg"),  # already small enough
    (photo_of((3000, 2000), "GIF"), ".gif"),            # animation would be lost
    (b"not a picture", ".jpg"),
])
def test_no_copy_when_not_needed_or_not_possible(data, ext):
    assert _display_copy(data, ext) is None


def test_imagemath_is_not_used():
    """CI accepts CVE-2026-137940 (a crash in PIL.ImageMath) only because we never call it."""
    backend = Path(__file__).resolve().parents[1]
    files = [f for folder in ("app", "tools", "seeds") for f in (backend / folder).rglob("*.py")]
    assert files
    assert [str(f) for f in files if "ImageMath" in f.read_text(encoding="utf-8")] == []
