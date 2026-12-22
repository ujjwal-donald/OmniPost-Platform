"""Adapter dry-run helpers used by POST /posts/{id}/validate."""
from app.services.publishing.base import MediaItem
from app.services.publishing.factory import get_adapter


def test_text_limit_per_platform():
    ig = get_adapter("instagram")
    assert ig.validate_text("x" * 2_200) == []
    assert ig.validate_text("x" * 2_201)
    assert get_adapter("facebook").validate_text("x" * 2_201) == []
    assert get_adapter("linkedin").validate_text("x" * 3_001)


def test_empty_text_rejected():
    assert get_adapter("facebook").validate_text("   ")


def test_media_rules():
    assert get_adapter("instagram").validate_media([])            # IG needs an image
    assert get_adapter("instagram").validate_media(["a", "b"]) == []  # a carousel
    assert get_adapter("facebook").validate_media(["a"]) == []
    assert get_adapter("linkedin").validate_media(["a", "b"]) == []  # photos are posted


def test_facebook_media_rules():
    fb = get_adapter("facebook")
    photo, video = MediaItem(url="p", mime="image/jpeg"), MediaItem(url="v", kind="video", mime="video/mp4")
    for items in ([], [photo], [photo] * 10, [video], [MediaItem(url="m", kind="video", mime="video/quicktime")]):
        assert fb.validate_media(["x"] * len(items), items) == []
    for items, words in (([photo, video], "not both"), ([video, video], "not both"), ([photo] * 11, "at most 10"),
                         ([MediaItem(url="w", kind="video", mime="video/webm")], "MP4 or MOV")):
        (error,) = fb.validate_media(["x"] * len(items), items)
        assert words in error


def test_linkedin_media_rules():
    li = get_adapter("linkedin")
    jpg = MediaItem(url="a", mime="image/jpeg")
    assert li.validate_media(["a", "b"], [jpg, MediaItem(url="b", mime="image/png")]) == []
    assert li.validate_media(["a"], [MediaItem(url="a", mime="image/gif")]) == []
    assert li.validate_media(["a"], [MediaItem(url="a", mime=None)]) == []  # unknown format: let LinkedIn decide

    (video_error,) = li.validate_media(["a", "v"], [jpg, MediaItem(url="v", kind="video", mime="video/mp4")])
    assert "video" in video_error

    (webp_error,) = li.validate_media(["w"], [MediaItem(url="w", mime="image/webp")])
    assert "WEBP" in webp_error and "JPG, PNG or GIF" in webp_error

    assert li.validate_media(["x"] * 21, [jpg] * 21)  # more than 20 photos


def test_media_item_from_post_media():
    class Row:
        media_type = type("T", (), {"value": "video"})()
        meta = {"mime": "video/mp4"}
        alt_text = ""

    item = MediaItem.from_post_media(Row(), "https://x/v.mp4")
    assert (item.kind, item.mime, item.alt_text) == ("video", "video/mp4", None)


def test_render_text_uses_platform_emoji():
    assert "🔗 Go" in get_adapter("linkedin").render_text("c", [], "Go")
    assert "👉 Go" in get_adapter("facebook").render_text("c", [], "Go")
