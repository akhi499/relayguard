"""Linux-only mock soak. Uses one temporary key, reports process RSS and latencies."""

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from statistics import quantiles
from uuid import uuid4

import httpx

from app import config as cfg
from app.main import app


async def run(seconds):
    if not cfg.MOCK or not os.getenv("TEST_GATEWAY"):
        raise SystemExit("Requires TEST_GATEWAY=1 and mock mode")
    os.environ["ADMIN_TOKEN"] = uuid4().hex
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as c,
    ):
        admin = {"Authorization": "Bearer " + app.state.token}
        start = time.monotonic()
        key = (
            (
                await c.post(
                    "/admin/keys",
                    headers=admin,
                    json=dict(
                        name="Soak test",
                        max_budget_usd=10000,
                        rpm_limit=10000,
                        budget_window="lifetime",
                        allowed_models=["gpt-4o"],
                    ),
                )
            )
            .raise_for_status()
            .json()
        )
        h = {"Authorization": "Bearer " + key["key"], "X-Mock-Failure": "ok"}
        durations = []
        count = 0
        report = start
        baseline = None
        try:
            while time.monotonic() - start < seconds:
                before = time.monotonic()
                result = await c.post(
                    "/v1/chat/completions",
                    headers=h,
                    json=dict(
                        model="gpt-4o",
                        stream=count % 10 == 0,
                        messages=[dict(role="user", content="ping")],
                    ),
                )
                result.raise_for_status()
                if count % 10 == 0 and result.text.count("[DONE]") != 1:
                    raise RuntimeError("Unclean SSE")
                count += 1
                durations.append((time.monotonic() - before) * 1000)
                if (
                    time.monotonic() - report >= 60
                    or time.monotonic() - start >= seconds
                ):
                    rss = (
                        int(
                            (
                                await asyncio.to_thread(
                                    Path("/proc/self/statm").read_text
                                )
                            ).split()[1]
                        )
                        * os.sysconf("SC_PAGE_SIZE")
                        // 1048576
                    )
                    depth = await app.state.writer.depth()
                    print(
                        json.dumps(
                            dict(
                                requests=count,
                                rss_mib=rss,
                                elapsed=round(time.monotonic() - start),
                                p95_ms=round(quantiles(durations, n=100)[94], 2)
                                if len(durations) > 1
                                else None,
                                backlog=depth,
                            )
                        ),
                        flush=True,
                    )
                    if baseline is None and time.monotonic() - start >= 600:
                        baseline = rss
                    if baseline and rss > baseline + 128:
                        raise RuntimeError("RSS grew over 128 MiB after warmup")
                    if depth > 1000 or app.state.writer.failed:
                        raise RuntimeError("Outbox stalled")
                    durations.clear()
                    report = time.monotonic()
        finally:
            (
                await c.delete("/admin/keys/" + key["id"], headers=admin)
            ).raise_for_status()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seconds", type=int, default=86400)
    asyncio.run(run(p.parse_args().seconds))
