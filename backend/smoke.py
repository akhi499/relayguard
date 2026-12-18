"""Run against the local Compose stack. Only the standard library is required."""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("Unexpected redirect from local gateway")


urlopen = build_opener(ProxyHandler({}), LocalOnly()).open


def endpoint(port, variable):
    if os.getenv("SMOKE_ADMIN"):
        return "http://127.0.0.1:" + str(int(os.getenv(variable, port)))
    address = subprocess.check_output(
        ["docker", "compose", "port", "control-plane-ui", str(port)], text=True
    ).strip()
    host, _, published = address.rpartition(":")
    if host != "127.0.0.1" or not published.isdigit():
        raise SystemExit("Expected a loopback-only Compose deployment")
    return "http://" + address


admin = (
    os.getenv("SMOKE_ADMIN")
    or subprocess.check_output(
        ["docker", "compose", "exec", "-T", "proxy-api", "cat", "/tmp/admin-token"],
        text=True,
    ).strip()
)
ui = endpoint(8080, "UI_PORT")
api = endpoint(8000, "API_PORT")


def call(path, key=admin, data=None, method=None, headers=None):
    return urlopen(
        Request(
            path,
            data=json.dumps(data).encode() if data else None,
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
                **(headers or {}),
            },
            method=method,
        ),
        timeout=10,
    )


def denied(path, key, code):
    try:
        call(path, key)
    except HTTPError as e:
        assert e.code == code
    else:
        raise AssertionError("unexpected access")


assert b"Relayguard" in urlopen(ui, timeout=10).read()
denied(api + "/admin/keys", "none", 404)
denied(ui + "/admin/keys", "none", 401)
config = json.load(call(ui + "/admin/keys"))
assert config["mock"], "Only run smoke tests against mock mode"
assert config["keys"] and json.load(call(ui + "/admin/metrics"))["requests"] > 0
key = json.load(
    call(
        ui + "/admin/keys",
        data={
            "name": "Smoke",
            "allowed_models": ["gpt-4o", "gemini-2.5-flash"],
            "max_budget_usd": 1,
            "fallback_model": "gemini-2.5-flash",
        },
    )
)
token = key["key"]
try:
    assert len(json.load(call(api + "/v1/models", token))["data"]) == 2
    body = {
        "model": "gpt-4o",
        "messages": [{"role": "user", "content": "Test streaming"}],
        "stream": True,
    }
    with call(
        api + "/v1/chat/completions", token, body, headers={"X-Mock-Failure": "429"}
    ) as stream:
        assert stream.headers.get("X-Proxy-Fallback") == "true"
        assert b"content" in stream.readline()
        first = time.perf_counter()
        tail = stream.read()
        assert b"usage" in tail and tail.count(b"[DONE]") == 1
        assert time.perf_counter() - first > 0.10, "stream appears buffered"
    if os.environ.get("TEST_COMPOSE_RESTART") == "1":

        def balance():
            row = next(
                x
                for x in json.load(call(ui + "/admin/keys"))["keys"]
                if x["id"] == key["id"]
            )
            assert row["available"] and float(row["current_spend_usd"]) > 0
            return row["current_spend_usd"]

        retry = {"Idempotency-Key": "recovery-test", "X-Mock-Failure": "ok"}
        req = dict(body, stream=False)
        first_reply = json.load(
            call(api + "/v1/chat/completions", token, req, headers=retry)
        )
        expected = balance()
        subprocess.run(["docker", "compose", "restart", "redis"], check=True)
        for _ in range(30):
            try:
                assert balance() == expected
                break
            except HTTPError as exc:
                if exc.code != 503:
                    raise
                time.sleep(1)
        else:
            raise AssertionError("Redis did not recover")
        with call(api + "/v1/chat/completions", token, req, headers=retry) as reply:
            assert reply.headers.get("X-Proxy-Replay") == "true"
            assert json.load(reply) == first_reply
        assert balance() == expected
finally:
    call(ui + "/admin/keys/" + key["id"], method="DELETE").close()
denied(api + "/v1/models", token, 401)
print("Compose smoke test passed")


def verify_parallel_budget():
    """Compare HTTP outcomes with the ledger and independently persisted events."""
    count = 50
    start = Barrier(count, timeout=30)
    account = json.load(
        call(
            ui + "/admin/keys",
            data={
                "name": "Concurrent budget evaluation",
                "allowed_models": ["gpt-4o"],
                "max_budget_usd": "0.01",
                "budget_window": "lifetime",
                "rpm_limit": 100,
                "concurrency_limit": count,
            },
        )
    )
    kid = account["id"]

    def attempt(i):
        payload = {
            "model": "gpt-4o",
            "messages": [{"role": "user", "content": "loop " * 756}],
        }
        start.wait()
        try:
            with call(
                api + "/v1/chat/completions",
                account["key"],
                payload,
                headers={
                    "X-Mock-Failure": "ok",
                    "Cache-Control": "no-store",
                    "Idempotency-Key": f"task-{i}",
                },
            ) as response:
                usage = json.load(response)["usage"]
                assert (
                    usage["prompt_tokens"] == 760 and usage["completion_tokens"] == 10
                )
                return response.headers["X-Request-Id"], response.status
        except HTTPError as err:
            assert (
                err.code == 429 and json.load(err)["error"]["code"] == "budget_exceeded"
            )
            return err.headers["X-Request-Id"], err.code

    try:
        with ThreadPoolExecutor(max_workers=count) as workers:
            outcomes = dict(workers.map(attempt, range(count)))
        assert len(outcomes) == count and list(outcomes.values()).count(200) == 5
        for _ in range(30):
            logs = json.load(call(ui + "/admin/logs?key=" + kid), parse_float=Decimal)
            if len(logs) == count:
                break
            time.sleep(0.2)
        assert (
            len(logs) == count
            and {x["request_id"]: x["status_code"] for x in logs} == outcomes
        )
        actual = sum(x["cost_usd"] for x in logs)
        ledger = next(
            x["current_spend_usd"]
            for x in json.load(call(ui + "/admin/keys"), parse_float=Decimal)["keys"]
            if x["id"] == kid
        )
        assert actual == ledger == Decimal("0.01")
        print(
            f"HTTP budget test passed: 5 accepted, 45 budget rejections, {len(logs)} matching logs, ledger USD {ledger}"
        )
    finally:
        call(ui + "/admin/keys/" + kid, method="DELETE").close()


verify_parallel_budget()
