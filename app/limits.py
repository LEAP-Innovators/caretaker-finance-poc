"""How big an upload may be, checked before the form is read.

FastAPI reads a whole multipart form (into memory, then a temporary file) before a route sees it, so a route that
checks the photo's size afterwards has already taken the whole upload in. This checks first: a request that says it is
bigger than its path allows gets 413 at once, and one that sends more than it said (or says nothing, chunked) is cut
off with 413 as soon as it passes the limit. Other paths are not limited here.
"""
from __future__ import annotations

import json

from fastapi import HTTPException

from .receipts import reading as receipt_reading
from .reconcile import statements
from .safe import reading as policy_reading

# Room for the form's other fields and its part headers, besides the file itself.
FORM = 64 * 1024
LIMITS = {
    "/receipts/scan": receipt_reading.MAX_IMAGE_BYTES + FORM,
    "/reconcile/statements": statements.MAX_BYTES + FORM,
    "/safe/documents": policy_reading.MAX_BYTES + FORM,
}


class TooLarge(HTTPException):
    """Raised while the form is read: FastAPI turns it into the 413 answer (it would turn any other error there
    into a 400)."""

    def __init__(self):
        super().__init__(413, "upload_too_large")


def _limit(scope) -> int | None:
    if scope["type"] != "http" or scope["method"] != "POST":
        return None
    path = scope["path"]
    root = scope.get("root_path") or ""
    if root and path.startswith(root):  # under a gateway path (/qa/caretaker/...)
        path = path[len(root):]
    return LIMITS.get(path.rstrip("/") or "/")


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        limit = _limit(scope)
        if limit is None:
            return await self.app(scope, receive, send)
        said = dict(scope.get("headers") or []).get(b"content-length")
        try:
            if said is not None and int(said) > limit:
                return await _too_large(send)
        except ValueError:
            return await _too_large(send, 400, "invalid_content_length")
        seen = 0
        started = False

        async def counted():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise TooLarge()
            return message

        async def tracked(message):
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except TooLarge:
            if not started:
                await _too_large(send)


async def _too_large(send, status: int = 413, reason: str = "upload_too_large") -> None:
    body = json.dumps({"detail": reason}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})
