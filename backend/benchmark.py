"""Isolate gateway overhead with real Redis, in-process HTTP and a zero-delay upstream."""

import asyncio
import os
from statistics import median, quantiles
from time import perf_counter
from unittest.mock import patch

import httpx

from app import config as cfg
from app.main import app


async def upstream(*args):
    yield {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }


async def measure():
    if not cfg.MOCK or not os.getenv("TEST_GATEWAY"):
        raise RuntimeError("Use disposable mock databases with TEST_GATEWAY=1")
    with (
        patch("app.proxy.dispatch", upstream),
        patch.object(cfg, "SEED", False),
        patch.dict(os.environ, {"ADMIN_TOKEN": "benchmark" * 4}),
    ):
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://bench"
            ) as client,
        ):
            admin = {"Authorization": "Bearer " + app.state.token}
            key = (
                (
                    await client.post(
                        "/admin/keys",
                        json=dict(
                            name="Benchmark",
                            allowed_models=["gpt-4o"],
                            max_budget_usd=1,
                            rpm_limit=1000,
                        ),
                        headers=admin,
                    )
                )
                .raise_for_status()
                .json()
            )
            durations = []
            try:
                for i in range(210):
                    start = perf_counter()
                    res = await client.post(
                        "/v1/chat/completions",
                        headers={"Authorization": "Bearer " + key["key"]},
                        json={
                            "model": "gpt-4o",
                            "messages": [{"role": "user", "content": "hello"}],
                        },
                    )
                    res.raise_for_status()
                    if i >= 10:
                        durations.append(1000 * (perf_counter() - start))
            finally:
                start = perf_counter()
                (
                    await client.delete("/admin/keys/" + key["id"], headers=admin)
                ).raise_for_status()
                print("Revoke ms", round(1000 * (perf_counter() - start), 2))
            print(
                f"{len(durations)} sequential requests, ms: p50={median(durations):.2f} p95={quantiles(durations, n=100)[94]:.2f}"
            )


if __name__ == "__main__":
    asyncio.run(measure())
