from app.core.security import resolve_platform_content, resolve_platform_format
from app.models.enums import SocialPlatform
from app.services.publishing.base import SocialPublishAdapter
from app.services.publishing.facebook import FacebookAdapter
from app.services.publishing.instagram import InstagramAdapter
from app.services.publishing.linkedin import LinkedInAdapter
from app.services.publishing.x import XAdapter

_ADAPTERS: dict[SocialPlatform, type[SocialPublishAdapter]] = {
    SocialPlatform.FACEBOOK: FacebookAdapter,
    SocialPlatform.INSTAGRAM: InstagramAdapter,
    SocialPlatform.LINKEDIN: LinkedInAdapter,
    SocialPlatform.X: XAdapter,
}


def get_adapter(platform: SocialPlatform | str) -> SocialPublishAdapter:
    if isinstance(platform, str):
        platform = SocialPlatform(platform.lower())
    try:
        return _ADAPTERS[platform]()
    except KeyError:
        raise ValueError(f"No adapter registered for platform: {platform}") from None


def published_text(post, platform: str) -> str:
    """The exact words that go out on one platform; empty for a format that
    shows none (an Instagram Story)."""
    adapter = get_adapter(platform)
    if not adapter.has_text(resolve_platform_format(post, platform)):
        return ""
    return adapter.render_text(*resolve_platform_content(post, platform))
