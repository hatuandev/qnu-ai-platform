"""HTTP middleware: pure ASGI correlation id, timing and CORS.

Uses a pure ASGI middleware instead of Starlette's BaseHTTPMiddleware so
StreamingResponse / SSE endpoints never run inside an extra anyio cancel scope
that can disrupt asyncpg connection teardown on client disconnect.
"""

from __future__ import annotations

import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from qnu.platform.config import Settings
from qnu.platform.correlation import new_correlation_id, set_correlation_id
from qnu.platform.logging import get_logger
from qnu.platform.metrics import observe_request

logger = get_logger(__name__)


class CorrelationMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        correlation_id = headers.get("x-correlation-id") or new_correlation_id()
        set_correlation_id(correlation_id)
        started = time.perf_counter()
        status_code = 500
        method = scope.get("method", "")
        path = scope.get("path", "")

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = MutableHeaders(scope=message)
                resp_headers["x-correlation-id"] = correlation_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = int((time.perf_counter() - started) * 1000)
            observe_request(method, path, status_code, duration_ms)
            logger.info(
                "http_request",
                method=method,
                path=path,
                status=status_code,
                duration_ms=duration_ms,
            )


def setup_middlewares(app: FastAPI, settings: Settings) -> None:
    app.add_middleware(CorrelationMiddleware)
    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.allowed_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
