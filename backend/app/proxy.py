import asyncio
import json
import re
from datetime import UTC, datetime
from time import perf_counter, time
from uuid import UUID, uuid4

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from redis.exceptions import RedisError

from . import config as cfg
from .billing import ceiling, price, usage
from .guardrails import Hold, digest
from .router import Chat, Failure, bounds, dispatch, failure, first

api = APIRouter(prefix="/v1")


def error(status, reason, headers=None):
    kind = {
        429: "rate_limit_error",
        401: "authentication_error",
        403: "permission_error",
    }.get(status, "server_error" if status >= 500 else "invalid_request_error")
    return JSONResponse(
        dict(
            error=dict(
                message=reason.replace("_", " ").capitalize(),
                type=kind,
                param=None,
                code=reason,
            )
        ),
        status,
        headers,
    )


async def auth(request):
    value = request.headers.get("authorization", "")
    if not value.startswith("Bearer sk-guard-") or len(value) > 100:
        return None
    key = "auth:" + digest(value[7:])
    raw = await request.app.state.r.get(key)
    if raw:
        p = json.loads(raw)
        if (
            p.get("expires_at")
            and datetime.fromisoformat(p["expires_at"]).timestamp() <= time()
        ):
            return None
        if request.app.state.journal.valid(p["id"], raw):
            return key, raw, p


@api.get("/models")
async def models(request: Request):
    result = await auth(request)
    if not result:
        return error(401, "invalid_api_key")
    return dict(
        object="list",
        data=[
            dict(id=name, object="model", created=0, owned_by=m["provider"])
            for name, m in request.app.state.models.items()
            if name in result[2]["allowed_models"]
        ],
    )


class Trace:
    def __init__(self, state, p, chat):
        self.state = state
        self.start = perf_counter()
        self.headers = {"X-Request-Id": str(uuid4()), "X-Proxy-Cache": "BYPASS"}
        self.input_bytes = sum(
            len(str(message.content).encode()) for message in chat.messages
        )
        self.uncertain = False
        self.idem = None
        self.allow_store = True
        self.attempts = []
        self.data = dict(
            request_id=UUID(self.headers["X-Request-Id"]),
            virtual_key_id=UUID(p["id"]),
            requested_model=chat.model,
            cache_hit=False,
            fallback_used=False,
            cost_usd=cfg.usd(0),
            savings_usd=cfg.usd(0),
            prompt_tokens=0,
            completion_tokens=0,
            cached_tokens=0,
            reasoning_tokens=0,
        )
        if cfg.LOG_PROMPTS:
            self.data["prompt"] = state.journal.seal(
                "prompt:" + self.headers["X-Request-Id"],
                json.dumps([m.model_dump() for m in chat.messages])[:4096],
            )

    def pending(self, cost):
        return dict(
            self.data,
            created_at=datetime.now(UTC),
            cost_usd=self.data["cost_usd"] + cfg.usd(cost),
            status_code=503,
            error_reason="settlement_unconfirmed",
            total_latency_ms=int((perf_counter() - self.start) * 1000),
            attempts=json.dumps(self.attempts),
        )

    async def log(self, status, reason=None, body=None):
        self.data.update(
            status_code=status,
            error_reason=reason
            or ("reserved_unverified_usage" if self.uncertain else None),
            total_latency_ms=int((perf_counter() - self.start) * 1000),
        )
        self.data["attempts"] = json.dumps(self.attempts)
        replay = None
        if (
            self.allow_store
            and self.idem
            and body is not None
            and len(json.dumps(body)) <= 262144
        ):
            replay = dict(body=body, headers=self.headers)
        await self.state.writer.emit(self.data, self.idem, replay)

    async def fail(self, status, reason):
        await self.log(status, reason)
        return error(status, reason, self.headers)


class Attempt:
    def __init__(self, trace, hold, m, circuit):
        self.trace, self.hold, self.m, self.circuit = trace, hold, m, circuit
        self.usage = None
        self.output_bytes = 0
        self.source = None
        self.ended = False

    def observe(self, item):
        if self.usage is None:
            for choice in item.get("choices") or []:
                part = choice.get("delta") or choice.get("message") or {}
                if isinstance(part, dict) and part:
                    self.output_bytes += (
                        len(json.dumps(part, ensure_ascii=False).encode())
                        if part.get("tool_calls")
                        else len(str(part.get("content") or "").encode())
                    )
        if item.get("usage") is not None:
            self.usage = usage(item["usage"], self.m)

    async def finish(self, free=False, hit=False, success=None):
        if self.ended:
            return
        self.ended = True
        d = self.trace.data
        if free:
            cost = tokens = 0
        elif self.usage is not None:
            a, b, cached, thinking = self.usage
            d.update(
                prompt_tokens=a,
                completion_tokens=b,
                cached_tokens=cached,
                reasoning_tokens=thinking,
            )
            cost = price(self.m, self.usage)
            tokens = a + b
            if hit:
                d["savings_usd"] = cfg.usd(cost)
                cost = tokens = 0
        else:
            cost, tokens = self.hold.cost, self.hold.tokens
            self.trace.uncertain = True
            if self.output_bytes:
                # Display estimates only. They never authorize a refund.
                d.update(
                    prompt_tokens=(self.trace.input_bytes + 3) // 4,
                    completion_tokens=(self.output_bytes + 3) // 4,
                )
            self.trace.headers["X-Proxy-Accounting"] = "reserved"
        self.trace.attempts.append(
            dict(
                model=self.m["name"],
                provider=self.m["provider"],
                version=self.m.get("version", "mock"),
                cost_nano=cost,
                usage=self.usage,
                accounting="cache"
                if hit
                else "rejected"
                if free
                else "metered"
                if self.usage
                else "reserved",
            )
        )
        d["cost_usd"] += cfg.usd(cost)
        if self.source is not None:
            await self.source.aclose()
        if cost > self.hold.cost or tokens > self.hold.tokens:
            # Quarantine unexpected billing outside the configured bounds.
            journal = self.trace.state.journal
            async with journal.lock(self.hold.key):
                await journal.policy(self.hold.key, None, "")
                await self.hold.r.delete(self.hold.keys[0])
            self.trace.uncertain = True

        # Exact reservations already deducted both counters. Their random
        # receipt expires in Redis without a second synchronous AOF write.
        async def settle():
            if cost == self.hold.cost and tokens == self.hold.tokens:
                return
            if not await self.hold.settle(cost, tokens):
                raise RedisError("missing hold")

        if success is None:
            await settle()
        else:
            # Persist provider usage even if the quota store becomes unavailable
            # during the refund. The unreleased Redis hold remains conservative.
            await asyncio.gather(
                settle(),
                self.trace.log(
                    200, None if self.usage else "usage_unavailable", success
                ),
                self.hold.r.delete(self.circuit + ":fails"),
            )


def encode(obj):
    return "data: " + json.dumps(obj, separators=(",", ":"), allow_nan=False) + "\n\n"


class CompletionStream(StreamingResponse):
    def __init__(self, attempt, prelude):
        self.attempt = attempt
        self.prelude = prelude
        self.status, self.reason = 499, "client_disconnected"
        super().__init__(
            self.generate(),
            media_type="text/event-stream",
            headers={
                **attempt.trace.headers,
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    async def generate(self):
        a = self.attempt
        try:
            for item in self.prelude:
                a.observe(item)
                yield encode(item)
            async with asyncio.timeout(120):
                async for item in a.source:
                    a.observe(item)
                    yield encode(item)
            self.status, self.reason = 200, None if a.usage else "usage_unavailable"
        except (Failure, httpx.HTTPError, ValueError, TimeoutError, TypeError):
            a.usage = None
            self.status, self.reason = 502, "stream_interrupted"
            yield encode(
                {
                    "error": {
                        "message": "Stream interrupted",
                        "type": "server_error",
                        "code": self.reason,
                        "param": None,
                    }
                }
            )
        yield "data: [DONE]\n\n"

    async def __call__(self, scope, receive, send):
        a = self.attempt
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    if self.status != 200:
                        a.usage = None
                    await a.finish()
                    if self.status == 502:
                        await failure(a.hold.r, a.circuit)
                    elif self.status == 200:
                        await a.hold.r.delete(a.circuit + ":fails")
                except (RedisError, httpx.HTTPError):
                    self.reason = "settlement_unavailable"
                await a.trace.log(self.status, self.reason)


@api.post("/chat/completions")
async def completions(request: Request, chat: Chat):
    state = request.app.state
    r = state.r
    credentials = await auth(request)
    if len(request.headers.getlist("authorization")) != 1 or not credentials:
        return error(401, "invalid_api_key")
    key, raw, p = credentials
    if state.writer.backlog >= cfg.MAX_BACKLOG or (
        state.writer.failed and await state.writer.depth() >= cfg.MAX_BACKLOG
    ):
        return error(503, "telemetry_backlog")
    t = Trace(state, p, chat)
    kid = p["id"]
    if state.inflight.get(kid, 0) >= p["concurrency_limit"]:
        return await t.fail(429, "concurrency_exceeded")
    state.inflight[kid] = state.inflight.get(kid, 0) + 1
    request.scope["admitted_key"] = kid
    if chat.model not in p["allowed_models"]:
        return await t.fail(403, "model_not_allowed")
    if chat.model not in state.models:
        return await t.fail(400, "model_unavailable")
    idem = request.headers.get("idempotency-key")
    t.allow_store = "no-store" not in request.headers.get("cache-control", "").lower()
    if idem is not None:
        if (
            not re.fullmatch("[a-zA-Z0-9_.:-]{1,128}", idem)
            or len(request.headers.getlist("idempotency-key")) != 1
        ):
            return await t.fail(400, "invalid_idempotency_key")
        t.idem = digest(kid + ":" + idem)
        fingerprint = digest(
            p["version"]
            + json.dumps(
                chat.model_dump(exclude_none=True),
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        prior = await state.journal.claim(
            t.idem, fingerprint, t.headers["X-Request-Id"]
        )
        if prior:
            original, rid, reply = prior
            if original != fingerprint:
                return error(409, "idempotency_conflict")
            if not reply:
                return error(
                    409,
                    "already_submitted",
                    {"X-Request-Id": rid, "x-should-retry": "false"},
                )
            record = state.journal.open("replay:" + t.idem, reply)
            return JSONResponse(
                record["body"], headers={**record["headers"], "X-Proxy-Replay": "true"}
            )
    control = request.headers.get("cache-control", "").lower()
    cache = (
        cfg.TTL > 0
        and not chat.stream
        and (chat.temperature == 0 or bool(control))
        and "no-store" not in control
        and "no-cache" not in control
    )
    forced = request.headers.get("x-mock-failure") if cfg.MOCK else None
    if forced:
        cache = False
    cache_key = (
        (
            "cache:"
            + p["id"]
            + ":"
            + p["version"]
            + ":"
            + digest(
                json.dumps(
                    chat.model_dump(exclude_none=True),
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        )
        if cache
        else ""
    )
    routes = list(dict.fromkeys([chat.model, *p["fallback_chain"]]))
    last = Failure(503, "circuit_open")
    first_attempt = True
    for i, name in enumerate(routes):
        if name not in state.models or name not in p["allowed_models"]:
            continue
        m = state.models[name]
        if m.get("expires", float("inf")) <= time():
            return await t.fail(503, "pricing_expired")
        t.data["price_version"] = m.get("version", "mock")
        if chat.limit > m["mo"]:
            if i:
                continue
            return await t.fail(400, "output_limit_exceeded")
        circuit = f"circuit:{m['provider']}:{name}"
        hit = await r.get(cache_key) if cache and not i else None
        if not hit and await r.exists(circuit):
            continue
        t.data.update(served_model=name, provider=m["provider"], fallback_used=bool(i))
        if i:
            t.headers["X-Proxy-Fallback"] = "true"
        if cache:
            t.headers["X-Proxy-Cache"] = "HIT" if hit else "MISS"
        # Rate-limit optional token counting before any prompt leaves the host.
        # A separate, short minimum reservation checks the key, ledger and caps.
        if not hit and m.get("counted"):
            gate = Hold(r, key, raw, p, *ceiling(m, 1, chat.limit))
            code = await gate.reserve(state.journal, t.pending(0), first_attempt)
            if code != "ok":
                return await t.fail(
                    {"invalid_api_key": 401, "ledger_unavailable": 503}.get(code, 429),
                    code,
                )
            first_attempt = False
            if not await gate.settle(0, 0):
                return await t.fail(503, "ledger_unavailable")
        hold = Hold(
            r, key, raw, p, *((0, 0) if hit else await bounds(state.http, chat, m))
        )
        result = await hold.reserve(state.journal, t.pending(hold.cost), first_attempt)
        if result != "ok":
            return await t.fail(
                {"invalid_api_key": 401, "ledger_unavailable": 503}.get(result, 429),
                result,
            )
        first_attempt = False
        a = Attempt(t, hold, m, circuit)
        if hit:
            response = state.journal.open(cache_key, hit)
            t.data["cache_hit"] = True
            a.observe(response)
            await a.finish(hit=True)
            await t.log(200, body=response)
            return JSONResponse(response, headers=t.headers)
        started = perf_counter()
        a.source = dispatch(
            state.http, chat, m, forced if not i else ("ok" if forced else None)
        )
        try:
            async with asyncio.timeout(cfg.TTFT if chat.stream else 60):
                prelude, content = await first(a.source, chat.stream)
        except Failure as exc:
            last = exc
        except (TimeoutError, httpx.TimeoutException):
            last = Failure(504, "ttft_timeout" if chat.stream else "upstream_timeout")
        except (
            httpx.HTTPError,
            ValueError,
            StopAsyncIteration,
            TypeError,
            AttributeError,
        ):
            last = Failure(502)
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await a.finish()
                await t.log(499, "client_disconnected")
            raise
        else:
            if chat.stream:
                if content:
                    t.data["ttft_ms"] = int((perf_counter() - started) * 1000)
                return CompletionStream(a, prelude)
            response = prelude[0]
            a.observe(response)
            await a.finish(success=response)
            if cache and not i and a.usage:
                encoded = json.dumps(response, allow_nan=False)
                if len(encoded) < 262144:
                    await r.set(
                        cache_key, state.journal.seal(cache_key, response), ex=cfg.TTL
                    )
            return JSONResponse(response, headers=t.headers)
        await a.finish(free=last.free)
        if last.status != 429 and last.status < 500:
            break
        await failure(r, circuit)
    return await t.fail(last.status, last.reason)
