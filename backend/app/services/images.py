"""Opening photos people send us, safely.

A file of under 1 MB can unpack to a gigabyte of pixels, so the size written in
the header is checked before anything is unpacked, and only a few photos are
unpacked at the same time."""
import io
import threading

from PIL import Image

MAX_PIXELS = 50_000_000        # a 48-megapixel phone photo fits
_AT_ONCE = threading.BoundedSemaphore(2)
Image.MAX_IMAGE_PIXELS = MAX_PIXELS   # Pillow's own check, for anything opened elsewhere


class PhotoTooLarge(ValueError):
    pass


def open_photo(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > MAX_PIXELS:
        raise PhotoTooLarge(f"{img.width} x {img.height}")
    return img


def one_at_a_time():
    """`with one_at_a_time():` around work that unpacks a photo (at most two at once)."""
    return _AT_ONCE
