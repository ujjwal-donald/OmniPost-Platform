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
    assert get_adapter("instagram").validate_media(["a", "b"])    # single image in MVP
    assert get_adapter("facebook").validate_media(["a"]) == []
    assert get_adapter("linkedin").validate_media(["a", "b"]) == []  # photos are posted


def test_meta_refuses_video_before_publishing():
    """Facebook and Instagram post photos only in Phase 1: a video must fail the
    pre-publish check, not reach Meta as a photo URL."""
    video = MediaItem(url="v", kind="video", mime="video/mp4")
    photo = MediaItem(url="p", mime="image/jpeg")
    for platform in ("facebook", "instagram"):
        adapter = get_adapter(platform)
        assert adapter.validate_media(["p"], [photo]) == []
        (error,) = adapter.validate_media(["v"], [video])
        assert "video" in error.lower() and "Phase 2" in error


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
