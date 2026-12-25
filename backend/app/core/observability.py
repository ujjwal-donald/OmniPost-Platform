"""Error reporting (Sentry) for the API, the workers and beat.

Off unless SENTRY_DSN is set, so local development and tests send nothing.

Privacy: customers' content and credentials must never leave for Sentry.
- send_default_pii=False: no cookies, no client IP, no logged-in user data;
- request bodies are never attached (captions, client names, passwords);
- Sentry's own scrubber also blanks keys like password / token / secret /
  authorization / cookie / csrf wherever they appear.
"""
import logging

from app.config import settings

logger = logging.getLogger("app")


def _without_query(event, _hint):
    """The part after "?" carries sign-in codes from Facebook, LinkedIn and X."""
    (event.get("request") or {}).pop("query_string", None)
    return event


def init_error_reporting(component: str) -> bool:
    """Start Sentry for one process kind ("api", "worker"). Returns True if on."""
    if not settings.SENTRY_DSN:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.httpx import HttpxIntegration
    from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        environment=settings.SENTRY_ENVIRONMENT or settings.ENVIRONMENT,
        release=settings.APP_VERSION,
        send_default_pii=False,
        max_request_body_size="never",
        event_scrubber=EventScrubber(recursive=True, denylist=[
            *DEFAULT_DENYLIST, "access_token", "refresh_token", "fernet", "access_token_encrypted", "media_urls", "link", "text"]),
        # The values of local variables hold passwords, access tokens and reset links.
        include_local_variables=False,
        before_send=_without_query,
        before_send_transaction=_without_query,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        # It would send request addresses along, and with them access tokens (see app/__init__.py).
        disabled_integrations=[HttpxIntegration()],
    )
    sentry_sdk.set_tag("component", component)
    logger.info("error reporting on (component=%s)", component)
    return True
