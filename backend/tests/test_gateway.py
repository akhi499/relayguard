"""Integration tests use disposable PostgreSQL and Redis databases."""

import asyncio
import json
import os
from decimal import Decimal
from time import perf_counter

import httpx
import pytest
from openai import AsyncOpenAI

from app import config as cfg
from app.guardrails import Hold, digest, scope
from app.main import app

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_GATEWAY"), reason="Set TEST_GATEWAY=1 for disposable services"
)
MODEL = "gpt-4o"
ALT = "gemini-2.5-flash"
POLICY = dict(name="test", max_budget_usd=1, allowed_models=[MODEL, ALT])
BODY = dict(model=MODEL, messages=[dict(role="user", content="hello")], temperature=0)
PATH = "/v1/chat/completions"


@pytest.fixture
async def client(monkeypatch):
    assert cfg.MOCK
    monkeypatch.setattr(cfg, "SEED", False)
    monkeypatch.setenv("ADMIN_TOKEN", "integration" * 4)
    async with app.router.lifespan_context(app):
        for name in [MODEL, ALT]:
            k = f"circuit:{app.state.models[name]['provider']}:{name}"
            await app.state.r.delete(k, k + ":fails")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={
                "Authorization": "Bearer " + app.state.token,
                "X-Mock-Failure": "ok",
            },
        ) as c:
            yield c


async def issue(c, **kwargs):
    resp = await c.post("/admin/keys", json={**POLICY, **kwargs})
    assert resp.status_code == 201, resp.text
    o = resp.json()
    return o["id"], {"Authorization": "Bearer " + o["key"]}


async def spend(c, key):
    return Decimal(
        str(
            next(
                k for k in (await c.get("/admin/keys")).json()["keys"] if k["id"] == key
            )["current_spend_usd"]
        )
    )


async def test_atomic(client):
    key, h = await issue(client, max_budget_usd=0.01, rpm_limit=100)
    data = {**BODY, "messages": [dict(role="user", content="loop " * 756)]}
    result = await asyncio.gather(
        *(client.post(PATH, json=data, headers=h) for _ in range(50))
    )
    assert sum(r.status_code == 200 for r in result) == 5
    assert (
        sum(
            r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"
            for r in result
        )
        == 45
    )
    assert await spend(client, key) == Decimal(".01")


async def test_kill_and_stale_policy(client):
    key, h = await issue(client)
    rawkey = h["Authorization"][7:]
    assert rawkey not in (await client.get("/admin/keys")).text
    assert (await client.get("/admin/logs", headers=h)).status_code == 401
    assert (await client.get("/v1/models")).status_code == 401
    auth = "auth:" + digest(rawkey)
    r = app.state.r
    raw = await r.get(auth)
    stale = Hold(r, auth, raw, json.loads(raw), 1, 1)
    assert (
        await client.put("/admin/keys/" + key, json={**POLICY, "rpm_limit": 3})
    ).status_code == 200
    assert await stale.reserve(app.state.journal, {}) == "invalid_api_key"
    start = perf_counter()
    assert (await client.delete("/admin/keys/" + key)).is_success
    print("Revoke ms", round((perf_counter() - start) * 1000, 2))
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 401
    assert (await client.put("/admin/keys/" + key, json=POLICY)).status_code == 409


async def test_cache_and_privacy(client, monkeypatch):
    monkeypatch.setattr("app.router.random.random", lambda: 1)
    client.headers.pop("X-Mock-Failure")
    key, h = await issue(client)
    _, other = await issue(client)
    for who, status in [(h, "MISS"), (h, "HIT"), (other, "MISS")]:
        reply = await client.post(PATH, json=BODY, headers=who)
        assert reply.headers["X-Proxy-Cache"] == status
    assert await spend(client, key) == Decimal(".0001125")
    await asyncio.wait_for(app.state.writer.drain(), 4)
    logs = (await client.get("/admin/logs?key=" + key)).json()
    assert len(logs) == 2 and all(row["prompt"] is None for row in logs)
    assert any(row["cache_hit"] and not float(row["cost_usd"]) for row in logs)
    assert (await client.get("/admin/metrics")).json()["hits"] >= 1


@pytest.mark.parametrize(
    "policy,reason",
    [({"rpm_limit": 1}, "rpm_exceeded"), ({"tpm_limit": 15}, "tpm_exceeded")],
)
async def test_limits(client, policy, reason):
    _, h = await issue(client, **policy)
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 200
    assert (await client.post(PATH, json=BODY, headers=h)).json()["error"][
        "code"
    ] == reason


async def test_sdk_stream_fallback(client):
    key, h = await issue(client, fallback_model=ALT)
    sdk = AsyncOpenAI(
        api_key=h["Authorization"][7:],
        base_url="http://test/v1",
        http_client=client,
        max_retries=0,
    )
    assert {x.id for x in (await sdk.models.list()).data} == {MODEL, ALT}
    assert (await sdk.chat.completions.create(**BODY)).usage.total_tokens == 15
    stream = await sdk.chat.completions.create(
        **BODY, stream=True, extra_headers={"X-Mock-Failure": "timeout"}
    )
    chunks = [chunk async for chunk in stream]
    assert chunks[0].model == ALT and chunks[-1].usage.total_tokens == 15
    await asyncio.wait_for(app.state.writer.drain(), 4)
    log = (await client.get("/admin/logs?key=" + key)).json()[0]
    assert log["fallback_used"] and log["ttft_ms"] < log["total_latency_ms"]


async def test_circuit(client):
    _, h = await issue(client, fallback_chain=[ALT])
    for i in range(cfg.FAILURES + 1):
        reply = await client.post(
            PATH,
            headers={**h, "X-Mock-Failure": "429" if i < cfg.FAILURES else "ok"},
            json=BODY,
        )
        assert reply.headers["X-Proxy-Fallback"] == "true"
        assert reply.json()["model"] == ALT


async def test_ledger_and_validation(client):
    key, h = await issue(client, allowed_models=[MODEL])
    assert (
        await client.post(PATH, json={**BODY, "model": ALT}, headers=h)
    ).status_code == 403
    for bad in [
        {"n": 2},
        {"tools": [{}]},
        {"max_tokens": -1},
        {"max_tokens": 1, "max_completion_tokens": 2},
    ]:
        res = await client.post(PATH, json={**BODY, **bad}, headers=h)
        assert res.status_code == 400 and "hello" not in res.text
    assert (
        await client.post(PATH, content=b"x" * 131073, headers=h)
    ).status_code == 413
    await app.state.r.delete(scope(key)["lifetime"])
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 503


@pytest.fixture
async def provider(client, monkeypatch):
    """Switch just the dispatcher to the live path with an in-process transport."""
    calls = []
    replies = []

    async def handler(req):
        calls.append(req)
        return replies.pop(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(app.state, "http", http)
        monkeypatch.setattr(cfg, "MOCK", False)
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
        monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
        yield calls, replies


async def test_route_isolation_and_exact_cost(client, provider):
    calls, replies = provider
    key, h = await issue(client, fallback_chain=[ALT])
    replies.extend(
        [
            httpx.Response(429, text="secret provider error"),
            httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 4},
                },
            ),
        ]
    )
    res = await client.post(
        PATH, json={**BODY, "max_tokens": 15}, headers={**h, "X-Provider": "private"}
    )
    assert res.status_code == 200 and "secret" not in res.text
    assert [req.url.host for req in calls] == [
        "api.openai.com",
        "generativelanguage.googleapis.com",
    ]
    assert [req.headers["authorization"] for req in calls] == [
        "Bearer test-openai",
        "Bearer test-gemini",
    ]
    assert all("x-provider" not in req.headers for req in calls)
    assert json.loads(calls[0].content)["max_completion_tokens"] == 15
    assert json.loads(calls[1].content)["max_tokens"] == 15
    assert await spend(client, key) == Decimal(".0000124")


class SplitStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'data: {"choices":[{"delta":{"role":"assistant"}}]}\r\n\r\n'
        yield b'data: {"choices":[{"delta":{"con'
        yield b'tent":"hello"}}]}\n\n'
        raise httpx.ReadError("private transport detail")


async def test_interrupted_stream_no_replay(client, provider):
    calls, replies = provider
    key, h = await issue(client, fallback_chain=[ALT])
    replies.append(httpx.Response(200, stream=SplitStream()))
    res = await client.post(PATH, json={**BODY, "stream": True}, headers=h)
    assert (
        len(calls) == 1
        and json.loads(calls[0].content)["stream_options"]["include_usage"]
    )
    assert "hello" in res.text and "stream_interrupted" in res.text
    assert "private" not in res.text and res.text.count("[DONE]") == 1
    assert await spend(client, key) == Decimal(".32512")


async def test_timeout_and_missing_usage(client, provider, monkeypatch):
    calls, replies = provider
    key, h = await issue(client, fallback_chain=[ALT])

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
            await asyncio.sleep(2)

    monkeypatch.setattr(cfg, "TTFT", 0.15)
    replies.extend(
        [
            httpx.Response(200, stream=Slow()),
            httpx.Response(
                200,
                content=b'data: {"choices":[{"delta":{"content":"backup"}}]}\n\ndata: [DONE]\n\n',
            ),
        ]
    )
    res = await client.post(PATH, json={**BODY, "stream": True}, headers=h)
    assert len(calls) == 2 and "backup" in res.text and "assistant" not in res.text
    assert res.headers["X-Proxy-Fallback"] == "true"
    assert await spend(client, key) == Decimal(".32512") + Decimal(".3158528")


async def test_denied_before_provider(client, provider):
    calls, _ = provider
    _, h = await issue(client, max_budget_usd=0.01)
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 429
    assert not calls


async def test_telemetry_outage(client, monkeypatch):
    key, h = await issue(client)

    class Offline:
        def acquire(self, **kwargs):
            raise ConnectionError

    writer = app.state.writer
    with monkeypatch.context() as patch:
        patch.setattr(writer, "db", Offline())
        res = await client.post(PATH, json=BODY, headers=h)
        assert res.is_success and await spend(client, key) > 0
        await asyncio.sleep(0.1)
    await asyncio.wait_for(writer.drain(), 4)
    assert (await client.get("/admin/logs?key=" + key)).json()[0][
        "request_id"
    ] == res.headers["X-Request-Id"]


@pytest.mark.parametrize("window", ["daily", "monthly", "lifetime"])
async def test_windows_and_idempotent_refund(client, window):
    key, h = await issue(client, budget_window=window)
    r = app.state.r
    auth = "auth:" + digest(h["Authorization"][7:])
    raw = await r.get(auth)
    hold = Hold(r, auth, raw, json.loads(raw), 500000000, 200)
    assert await hold.reserve(app.state.journal, {"request_id": key}) == "ok"
    assert await hold.reserve(app.state.journal, {"request_id": key}) == "ok"
    assert await spend(client, key) == Decimal(".50")
    assert await hold.settle(100000000, 50)
    await app.state.journal.run(
        lambda db: db.execute("DELETE FROM outbox WHERE id=?", (key,))
    )
    assert not await hold.settle(100000000, 50)
    assert await spend(client, key) == Decimal(".10")
    await r.delete(scope(key)[window])
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 503


async def test_provider_5xx(client, provider):
    calls, replies = provider
    key, h = await issue(client, fallback_chain=[ALT])
    replies.extend(
        [
            httpx.Response(503),
            httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 4},
                },
            ),
        ]
    )
    response = await client.post(PATH, json=BODY, headers=h)
    assert len(calls) == 2 and response.headers["X-Proxy-Fallback"] == "true"
    assert response.headers["X-Proxy-Accounting"] == "reserved"
    assert await spend(client, key) == Decimal(".3251324")


async def test_idempotency_concurrent_replay_and_conflict(client):
    key, h = await issue(client)
    h["Idempotency-Key"] = "run-1"
    results = await asyncio.gather(
        *(client.post(PATH, json=BODY, headers=h) for _ in range(20))
    )
    assert all(x.status_code in [200, 409] for x in results)
    assert (
        sum(x.status_code == 200 and "X-Proxy-Replay" not in x.headers for x in results)
        == 1
    )
    repeat = await client.post(PATH, json=BODY, headers=h)
    assert repeat.headers["X-Proxy-Replay"] == "true"
    assert await spend(client, key) == Decimal(".0001125")
    assert (
        await client.post(PATH, json={**BODY, "model": ALT}, headers=h)
    ).status_code == 409
    await client.delete("/admin/keys/" + key)
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 401


async def test_repeated_stream_is_never_dispatched(client):
    key, h = await issue(client)
    h["Idempotency-Key"] = "stream-2"
    for status in [200, 409]:
        assert (
            await client.post(PATH, json={**BODY, "stream": True}, headers=h)
        ).status_code == status
    assert await spend(client, key) == Decimal(".0001125")


async def test_stale_restore_and_revoke(client):
    key, h = await issue(client)
    r = app.state.r
    revision = scope(key)["lifetime"] + ":revision"
    auth = "auth:" + digest(h["Authorization"][7:])
    old_rev, raw = await r.mget([revision, auth])
    assert (await client.post(PATH, json=BODY, headers=h)).is_success
    await r.set(revision, old_rev)
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 503
    assert (await client.put("/admin/keys/" + key, json=POLICY)).status_code == 503
    await client.delete("/admin/keys/" + key)
    await r.set(auth, raw)
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 401


async def test_rotate_carries_budget_and_logs(client):
    key, h = await issue(client, max_budget_usd=".0001125")
    await client.post(PATH, json=BODY, headers=h)
    new = (await client.post("/admin/keys/" + key + "/rotate")).json()["key"]
    assert (await client.post(PATH, json=BODY, headers=h)).status_code == 401
    assert (
        await client.post(PATH, json=BODY, headers={"Authorization": "Bearer " + new})
    ).status_code == 429
    events = (await client.get("/admin/audit")).json()
    assert events[0]["action"] == "rotate" and new not in str(events)


async def test_parallel_limit_and_expiry(client):
    from datetime import UTC, datetime, timedelta

    key, h = await issue(
        client,
        concurrency_limit=1,
        expires_at=(datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
    )
    result = await asyncio.gather(
        *(client.post(PATH, json=BODY, headers=h) for _ in range(2))
    )
    assert sorted(x.status_code for x in result) == [200, 429]
    await asyncio.sleep(2)
    assert (await client.get("/v1/models", headers=h)).status_code == 401


async def test_flood(client):
    key, h = await issue(
        client, max_budget_usd=".01", rpm_limit=2000, concurrency_limit=512
    )
    data = {**BODY, "messages": [dict(role="user", content="loop " * 756)]}
    results = await asyncio.gather(
        *(client.post(PATH, json=data, headers=h) for _ in range(1000))
    )
    assert sum(x.status_code == 200 for x in results) == 5
    assert sum(x.status_code == 429 for x in results) == 995
    assert await spend(client, key) == Decimal(".01")


async def test_operator_viewer_mfa(client, monkeypatch):
    import base64
    import secrets

    import pyotp

    from app.operators import wrap

    monkeypatch.setenv("DATA_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    otp = pyotp.random_base32()
    token = secrets.token_urlsafe(32)
    name = "test" + token[:12]
    await app.state.db.execute(
        "INSERT INTO operators(name,role,token_hash,otp_secret) VALUES ($1,'viewer',$2,$3)",
        name,
        digest(token),
        wrap(name, otp),
    )
    h = {"Authorization": "Bearer " + token}
    assert (await client.get("/admin/keys", headers=h)).status_code == 401
    assert (
        await client.post("/admin/session", json={"otp": "abc"}, headers=h)
    ).status_code == 401
    data = {"otp": pyotp.TOTP(otp).now()}
    result = await client.post("/admin/session", json=data, headers=h)
    assert result.is_success
    assert (
        await client.post("/admin/session", json=data, headers=h)
    ).status_code == 401
    auth = {"Authorization": "Bearer " + result.json()["session"]}
    assert (
        await client.post("/admin/keys", json=POLICY, headers=auth)
    ).status_code == 403
    assert (await client.get("/admin/metrics", headers=auth)).is_success
    await client.delete("/admin/session", headers=auth)
    assert (await client.get("/admin/keys", headers=auth)).status_code == 401


async def test_prompt_and_cache_encrypted(client, monkeypatch):
    monkeypatch.setattr(cfg, "LOG_PROMPTS", True)
    monkeypatch.setattr("app.router.random.random", lambda: 1)
    client.headers.pop("X-Mock-Failure")
    key, h = await issue(client)
    await client.post(PATH, json=BODY, headers=h)
    await app.state.writer.drain()
    raw = await app.state.db.fetchval(
        "SELECT prompt FROM request_logs WHERE virtual_key_id=$1", key
    )
    assert "hello" not in raw
    assert "hello" in (await client.get("/admin/logs?key=" + key)).json()[0]["prompt"]
    async for k in app.state.r.scan_iter(match="cache:" + key + ":*"):
        assert "Mock response" not in await app.state.r.get(k)


@pytest.mark.parametrize(
    "model,host,field",
    [
        (MODEL, "api.openai.com", "input_tokens"),
        (ALT, "generativelanguage.googleapis.com", "totalTokens"),
        ("claude-sonnet-4-6", "api.anthropic.com", "input_tokens"),
    ],
)
async def test_counted_input(client, provider, monkeypatch, model, host, field):
    calls, replies = provider
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic")
    monkeypatch.setitem(app.state.models[model], "counted", True)
    key, h = await issue(client, max_budget_usd=".02", allowed_models=[model])
    replies.extend(
        [
            httpx.Response(200, json={field: 6}),
            httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 6, "completion_tokens": 4},
                },
            ),
        ]
    )
    result = await client.post(PATH, json={**BODY, "model": model}, headers=h)
    assert result.is_success and len(calls) == 2
    assert all(x.url.host == host for x in calls)
    assert await spend(client, key) < Decimal(".001")


async def test_restart_and_outbox(monkeypatch, tmp_path):
    from uuid import uuid4

    from app.journal import Journal

    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    key = str(uuid4())
    journal = Journal()
    await journal.policy(key, "policy", "prior")
    await journal.advance(
        key, "policy", "prior", "new", dict(request_id=key, prompt="private")
    )
    await journal.claim("idem", "fingerprint", key)
    await journal.close()
    reopened = Journal()
    try:
        assert reopened.fences[key][1] == "new"
        assert await reopened.claim("idem", "fingerprint", key) == (
            "fingerprint",
            key,
            None,
        )
        row = await reopened.run(
            lambda db: db.execute("SELECT body FROM outbox WHERE ready=1").fetchone()
        )
        assert "private" not in row[0]
        assert reopened.open("event:" + key, row[0])["prompt"] == "private"
    finally:
        await reopened.close()


async def test_count_preflight(client, monkeypatch):
    _, h = await issue(client, max_budget_usd=0.000001)
    monkeypatch.setitem(app.state.models[MODEL], "counted", True)

    async def unexpected(*args):
        raise AssertionError("Over-budget request reached counter")

    monkeypatch.setattr("app.proxy.bounds", unexpected)
    res = await client.post(PATH, json=BODY, headers=h)
    assert res.status_code == 429 and res.json()["error"]["code"] == "budget_exceeded"


@pytest.mark.parametrize(
    "bad",
    [
        b'{"temperature": NaN}',
        b'{"frequency_penalty": 1e400}',
        b"[" * 1500 + b"]" * 1500,
    ],
)
async def test_bad_json(client, bad):
    res = await client.post(
        PATH, content=bad, headers={"content-type": "application/json"}
    )
    assert res.status_code == 400 and res.json()["error"]["code"] == "invalid_request"


async def test_ambiguous_408_keeps_reservation(client, provider):
    _, replies = provider
    key, h = await issue(client)
    replies.append(httpx.Response(408))
    res = await client.post(PATH, json=BODY, headers=h)
    assert res.status_code == 424 and await spend(client, key) == Decimal(".32512")
