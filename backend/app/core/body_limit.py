"""Refuse oversized requests while they arrive, before anything reads them.

FastAPI reads and parses the whole body before it runs a single dependency, so
without this a stranger could send 100 MB of nonsense to the sign-in page and
make the server hold gigabytes: before the login check, the rate limit and the
field limits. nginx has the same limits; this one holds without nginx too."""
import json

from app.config import settings

_MB = 1024 * 1024
JSON_LIMIT = 1 * _MB            # the largest honest request (a post with every channel's text) is far below


def _limit(path: str) -> int:
    if path == "/api/v1/media/upload":
        return (settings.MAX_VIDEO_SIZE_MB + 2) * _MB
    if path.endswith("/logo"):
        return (settings.MAX_IMAGE_SIZE_MB + 1) * _MB
    return JSON_LIMIT


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit, seen, started, over = _limit(scope["path"]), 0, False, False
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            return await self._refuse(send)

        async def counted():
            nonlocal seen, over
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:       # sent in pieces, without saying how much
                    over = True
                    raise _TooLarge
            return message

        async def watched(message):
            nonlocal started
            if over and not started:   # FastAPI turned our stop into its own "bad request"
                raise _TooLarge
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except _TooLarge:
            if not started:
                await self._refuse(send)

    @staticmethod
    async def _refuse(send):
        body = json.dumps({"detail": "This request is too large."}).encode()
        await send({"type": "http.response.start", "status": 413, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})
