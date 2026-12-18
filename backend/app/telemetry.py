"""Acknowledge the local outbox only after PostgreSQL commits."""

import asyncio
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from . import config as cfg
from .guardrails import spends

FIELDS = "virtual_key_id request_id provider requested_model served_model prompt_tokens completion_tokens cost_usd savings_usd ttft_ms total_latency_ms status_code cache_hit fallback_used error_reason prompt created_at cached_tokens reasoning_tokens price_version attempts".split()
INSERT = f"INSERT INTO request_logs ({','.join(FIELDS)}) VALUES ({','.join('$' + str(i + 1) for i in range(len(FIELDS)))}) ON CONFLICT (request_id) DO NOTHING"


class Writer:
    def __init__(self, db, r, journal):
        self.db, self.r, self.journal = db, r, journal
        self.wake = asyncio.Event()
        self.next_purge = 0
        self.backlog = 0
        self.failed = False

    async def depth(self):
        return await self.journal.run(
            lambda db: db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
        )

    async def drain(self):
        self.wake.set()
        while await self.depth():  # noqa: ASYNC110
            await asyncio.sleep(0.02)

    def decode(self, rid, body):
        event = self.journal.open("event:" + rid, body)
        for name in ("virtual_key_id", "request_id"):
            event[name] = UUID(event[name])
        for name in ("cost_usd", "savings_usd"):
            event[name] = Decimal(str(event[name]))
        event["created_at"] = datetime.fromisoformat(event["created_at"])
        return tuple(event.get(k) for k in FIELDS)

    async def emit(self, event, idem=None, replay=None):
        event["created_at"] = datetime.now(UTC)
        await self.journal.finish(event, idem, replay)
        self.wake.set()

    async def purge(self):
        if time.monotonic() < self.next_purge:
            return
        await self.journal.run(
            lambda db: db.execute(
                "DELETE FROM retries WHERE expires<=?", (int(time.time()),)
            )
        )
        await self.db.execute(
            "DELETE FROM request_logs WHERE created_at < now()-$1::int*interval '1 day'",
            cfg.RETENTION,
        )
        self.next_purge = time.monotonic() + 3600

    async def flush(self):
        rows = await self.journal.run(
            lambda db: db.execute(
                "SELECT id,body FROM outbox WHERE ready=1 ORDER BY rowid LIMIT 250"
            ).fetchall()
        )
        if not rows:
            return False
        batch = [self.decode(*row) for row in rows]
        async with self.db.acquire(timeout=3) as c, c.transaction():
            await c.executemany(INSERT, batch)
            keys = await c.fetch(
                "SELECT id,budget_window FROM virtual_keys WHERE id=ANY($1::uuid[])",
                list({row[0] for row in batch}),
            )
            totals = await spends(self.r, keys)
            await c.executemany(
                "UPDATE virtual_keys SET current_spend_usd=$1 WHERE id=$2",
                [(amount, k["id"]) for k, amount in zip(keys, totals, strict=True)],
            )
        await self.journal.run(
            lambda db: db.executemany(
                "DELETE FROM outbox WHERE id=?", [(rid,) for rid, _ in rows]
            )
        )
        return True

    async def run(self):
        pause = 0.1
        while True:
            try:
                self.wake.clear()
                self.backlog = await self.depth()
                await self.purge()
                await asyncio.sleep(0.03)
                more = await self.flush()
                pause = 0.1
                self.failed = False
                if not more:
                    try:
                        await asyncio.wait_for(self.wake.wait(), 2)
                    except TimeoutError:
                        pass
            except Exception as err:
                logging.warning("Telemetry delayed (%s)", type(err).__name__)
                self.failed = True
                await asyncio.sleep(pause)
                pause = min(10, pause * 2)
