"""Refuses requests before they reach a route: wrong ``Host``, body too large (TASK-15.03).

Both answer with the standard error envelope and run inside ``RequestContextMiddleware``, so
a refused request is logged and counted like any other.
"""

import re
from collections.abc import Collection

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response
from app.core.errors import PayloadTooLargeError

_PORT = re.compile(r":\d*$")


class TrustedHostMiddleware:
    """Accept only requests addressed to one of our own names.

    Redirects are built from ``Host``, so an unchecked one lets whoever controls it (a
    poisoned cache, DNS rebinding) point users elsewhere. Starlette's own middleware is not
    used: it answers in plain text and cannot leave out paths. ``exempt_paths`` are for
    health checks and metrics scrapes, which address the container by IP.
    """

    def __init__(
        self, app: ASGIApp, *, allowed_hosts: Collection[str], exempt_paths: Collection[str] = ()
    ) -> None:
        self.app = app
        self.allowed_hosts = frozenset(allowed_hosts)
        self.exempt_paths = frozenset(exempt_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or "*" in self.allowed_hosts
            or scope["path"] in self.exempt_paths
            or _PORT.sub("", Headers(scope=scope).get("host", "")).lower() in self.allowed_hosts
        ):
            await self.app(scope, receive, send)
            return
        response = error_response(400, "INVALID_HOST", "The Host header is not valid.")
        await response(scope, receive, send)


class RequestBodyLimitMiddleware:
    """Refuse bodies over ``max_bytes`` with 413.

    FastAPI reads the whole JSON body into memory before any dependency runs, that is before
    authentication: without a limit, anyone could fill the server's memory. A declared
    length is refused at once; a body without one (chunked) is counted as it arrives.

    Uploads (``POST`` on a path matching ``upload_path``) are left out: that route streams
    its body and enforces the file limit itself (``app.uploads.receive``).
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int, upload_path: re.Pattern[str]) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.upload_path = upload_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (
            scope["method"] == "POST" and self.upload_path.fullmatch(scope["path"])
        ):
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared) > self.max_bytes:
            response = error_response(
                413,
                PayloadTooLargeError.default_code,
                PayloadTooLargeError.default_message,
                details={"max_bytes": self.max_bytes},
            )
            await response(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # An HTTPException, because FastAPI turns any other error raised while
                    # it reads the body into a 400.
                    raise HTTPException(413)
            return message

        await self.app(scope, limited_receive, send)
