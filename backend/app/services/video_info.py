"""Length and picture size of an MP4 or MOV file, read from its header.

Only the few header fields we need, so no video library is required.
Anything unreadable gives an empty result: the size and length checks are
then skipped and the platform decides."""
import struct
from typing import Iterator


MAX_BOXES = 5_000


def _boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """(type, content start, content end) of each box between start and end."""
    for _ in range(MAX_BOXES):     # a real file has a handful; 100 MB of empty ones took seconds
        if start + 8 > end:
            return
        size, kind = struct.unpack_from(">I4s", data, start)
        header = 8
        if size == 1:
            if start + 16 > end:
                return
            size, header = struct.unpack_from(">Q", data, start + 8)[0], 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            return
        yield kind, start + header, start + size
        start += size


def video_info(data: bytes) -> dict:
    """{"duration_seconds", "width", "height"}, as far as they are known."""
    info: dict = {}
    try:
        moov = next(((s, e) for kind, s, e in _boxes(data, 0, len(data)) if kind == b"moov"), None)
        if moov is None:
            return info
        for kind, start, end in _boxes(data, *moov):
            if kind == b"mvhd":
                scale, length = (struct.unpack_from(">IQ", data, start + 20) if data[start] == 1
                                 else struct.unpack_from(">II", data, start + 12))
                if scale and length:
                    info["duration_seconds"] = round(length / scale, 2)
            elif kind == b"trak" and "width" not in info:
                for inner, s, _ in _boxes(data, start, end):
                    if inner != b"tkhd":
                        continue
                    matrix = s + (52 if data[s] == 1 else 40)
                    a, _, _, _, d = struct.unpack_from(">5i", data, matrix)
                    width, height = (v >> 16 for v in struct.unpack_from(">II", data, matrix + 36))
                    if width and height:  # 0 x 0 is a sound track
                        if a == 0 and d == 0:  # filmed upright: stored sideways, turned when played
                            width, height = height, width
                        info["width"], info["height"] = width, height
    except (struct.error, IndexError):
        pass
    return info
