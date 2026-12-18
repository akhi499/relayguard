import asyncio
import contextlib
import logging
import sqlite3
from contextlib import asynccontextmanager

import asyncpg
import httpx
from cryptography.exceptions import InvalidTag
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from redis.asyncio import BlockingConnectionPool, Redis
from redis.exceptions import RedisError

from . import admin, operators, proxy
from . import config as cfg
from .journal import Journal
from .seed import initialize
from .telemetry import Writer


@asynccontextmanager
async def lifespan(app):
    s = app.state
    s.token = cfg.admin_token()
    s.inflight = {}
    async with (
        asyncpg.create_pool(
            cfg.DATABASE,
            min_size=1,
            max_size=10,
            command_timeout=10,
            timeout=5,
            server_settings={"timezone": "UTC"},
        ) as s.db,
        Redis.from_pool(
            BlockingConnectionPool.from_url(
                cfg.REDIS,
                decode_responses=True,
                socket_timeout=2,
                socket_connect_timeout=2,
                max_connections=64,
                timeout=5,
            )
        ) as s.r,
        httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(30, connect=5),
            limits=httpx.Limits(max_connections=256, max_keepalive_connections=64),
        ) as s.http,
    ):
        s.journal = Journal()
        try:
            s.models = await initialize(s.db, s.r, s.journal)
        except BaseException:
            await s.journal.close()
            raise
        s.writer = Writer(s.db, s.r, s.journal)
        task = asyncio.create_task(s.writer.run())
        try:
            yield
        finally:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(s.writer.drain(), 3)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await s.journal.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(admin.api)
app.include_router(operators.api)
app.include_router(proxy.api)


class Boundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def secure(message):
            if message["type"] == "http.response.start":
                headers = message["headers"]
                headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"cache-control", b"no-store"),
                    ]
                )
            await send(message)

        if scope["method"] in ("POST", "PUT"):
            body = bytearray()
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    return
                body.extend(msg.get("body", b""))
                if len(body) > 131072:
                    return await proxy.error(413, "request_too_large")(
                        scope, receive, secure
                    )
                if not msg.get("more_body"):
                    break
            # Reject invalid numeric literals and excessive JSON nesting before
            # validation, serialization or logging can turn them into a server error.
            import json
            import math

            def finite(value):
                n = float(value)
                if not math.isfinite(n):
                    raise ValueError("non-finite number")
                return n

            if body:
                try:
                    value = json.loads(body, parse_constant=finite, parse_float=finite)
                    json.dumps(value, ensure_ascii=False).encode("utf-8")
                    del value
                except (RecursionError, ValueError, UnicodeError):
                    return await proxy.error(400, "invalid_request")(
                        scope, receive, secure
                    )
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            try:
                return await self.app(scope, replay, secure)
            finally:
                kid = scope.get("admitted_key")
                if kid:
                    counts = scope["app"].state.inflight
                    counts[kid] -= 1
                    if not counts[kid]:
                        del counts[kid]
        await self.app(scope, receive, secure)


app.add_middleware(Boundary)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return proxy.error(400, "invalid_request")


@app.exception_handler(HTTPException)
async def problem(request, exc):
    return proxy.error(exc.status_code, exc.detail)


async def unavailable(request, exc):
    logging.warning("Dependency unavailable (%s)", type(exc).__name__)
    return proxy.error(503, "service_unavailable")


for cls in [
    RedisError,
    sqlite3.Error,
    InvalidTag,
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    OSError,
    TimeoutError,
]:
    app.add_exception_handler(cls, unavailable)


@app.get("/healthz")
async def health(request: Request):
    state = request.app.state
    await state.r.ping()
    if await state.writer.depth() >= cfg.MAX_BACKLOG:
        return proxy.error(503, "telemetry_backlog")
    return {"status": "ok"}
