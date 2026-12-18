import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from uuid import uuid4

from . import config as cfg
from .billing import live_profiles
from .guardrails import Policy, issue, scope

HERE = Path(__file__).parent


async def initialize(db, r, journal):
    async with db.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(876123)")
        await conn.execute((HERE / "schema.sql").read_text())
        mode = "mock" if cfg.MOCK else "live"
        await conn.execute(
            "INSERT INTO seed_versions VALUES ($1) ON CONFLICT DO NOTHING", mode
        )
        await r.set("gateway:mode", mode, nx=True)
        if await r.get("gateway:mode") != mode or await conn.fetchval(
            "SELECT EXISTS(SELECT FROM seed_versions WHERE name=$1)",
            "live" if cfg.MOCK else "mock",
        ):
            raise RuntimeError("Use separate databases for mock and live traffic")
        if not cfg.MOCK:
            return live_profiles()
        pricing = json.loads((HERE / "pricing.json").read_text(), parse_float=Decimal)
        await conn.executemany(
            """INSERT INTO model_pricing VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING""",
            pricing,
        )
        rows = await conn.fetch("SELECT * FROM model_pricing ORDER BY model_name")
        models = {}
        for row in rows:
            name, provider, ip, op, mi, mo = row.values()
            if provider not in cfg.PROVIDERS or not (
                0 < ip <= 1000
                and 0 < op <= 1000
                and 1 <= mi <= 2000000
                and 1 <= mo <= 1000000
            ):
                raise RuntimeError("Invalid provider or price bounds")
            if cfg.MOCK or os.getenv(cfg.PROVIDERS[provider][1]):
                models[name] = dict(
                    name=name,
                    provider=provider,
                    ip=int(ip * 1000),
                    op=int(op * 1000),
                    mi=mi,
                    mo=mo,
                )
        if not models:
            raise RuntimeError("Configure at least one provider key")
        if cfg.SEED and await conn.fetchval(
            "INSERT INTO seed_versions VALUES ('demo-1') ON CONFLICT DO NOTHING RETURNING name"
        ):
            await seed(conn, r, models, journal)
        return models


async def seed(conn, r, models, journal):
    rng = Random(24)
    now = datetime.now(UTC)
    for i, name in enumerate(
        ["Support assistant", "Product search", "Research agent", "Staging"]
    ):
        p = Policy(
            name=name,
            max_budget_usd=[8, 4, 12, 5][i],
            budget_window="monthly",
            allowed_models=list(models),
            fallback_model="gemini-2.5-flash",
            fallback_chain=["gemini-2.5-flash"],
        )
        key, _ = await issue(conn, r, p, journal)
        events = []
        sums = {k: 0 for k in scope(key).values()}
        for n in range(700 - i * 100):
            dt = now - timedelta(seconds=rng.randrange(7 * 86400))
            model = rng.choice(list(models))
            fallback = n % 27 == 1
            served = p.fallback_model if fallback else model
            m = models[served]
            hit = n % 4 == 0 and not fallback
            blocked = n % 51 == 2
            a, b = (
                (0, 0)
                if blocked
                else (rng.randrange(200, 2700), rng.randrange(100, 750))
            )
            amount = a * m["ip"] + b * m["op"]
            cost = 0 if hit else amount
            for k in scope(key, dt).values():
                if k in sums:
                    sums[k] += cost
            events.append(
                (
                    key,
                    uuid4(),
                    m["provider"],
                    model,
                    served,
                    a,
                    b,
                    cfg.usd(cost),
                    cfg.usd(amount if hit else 0),
                    None if hit or blocked else rng.randrange(60, 230),
                    rng.randrange(2, 8) if hit or blocked else rng.randrange(256, 1690),
                    429 if blocked else 200,
                    hit,
                    fallback,
                    "rpm_exceeded" if blocked else None,
                    dt,
                )
            )
        await conn.copy_records_to_table(
            "request_logs",
            columns="virtual_key_id request_id provider requested_model served_model prompt_tokens completion_tokens cost_usd savings_usd ttft_ms total_latency_ms status_code cache_hit fallback_used error_reason created_at".split(),
            records=events,
        )
        await r.mset(sums)
        await conn.execute(
            "UPDATE virtual_keys SET created_at=$1,current_spend_usd=$2 WHERE id=$3",
            now - timedelta(days=7),
            cfg.usd(sums[scope(key)["monthly"]]),
            key,
        )
        if i == 3:
            hashed = await conn.fetchval(
                "UPDATE virtual_keys SET is_active=false WHERE id=$1 RETURNING key_hash",
                key,
            )
            await r.delete("auth:" + hashed)
            await journal.policy(key, None, "")
