import json
import secrets
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from . import config as cfg
from .guardrails import Policy, digest, issue, policy_json, scope, spends
from .operators import admin, audit

api = APIRouter(prefix="/admin", dependencies=[Depends(admin)])


@api.get("/keys")
async def keys(request: Request):
    s = request.app.state
    rows = await s.db.fetch("""SELECT id,key_prefix,name,max_budget_usd,budget_window,rpm_limit,tpm_limit,
 allowed_models,fallback_model,fallback_chain,is_active,created_at,key_hash,expires_at,concurrency_limit FROM virtual_keys ORDER BY created_at DESC""")
    totals = await spends(s.r, rows)
    active = await s.r.mget(["auth:" + row["key_hash"] for row in rows]) if rows else []
    revs = (
        await s.r.mget([scope(row["id"])["lifetime"] + ":revision" for row in rows])
        if rows
        else []
    )
    result = []
    for row, total, live, rev in zip(rows, totals, active, revs, strict=True):
        data = dict(row)
        del data["key_hash"]
        ok = bool(
            live and rev and s.journal.fences.get(str(row["id"])) == (digest(live), rev)
        )
        data.update(
            current_spend_usd=total,
            available=ok
            and (not row["expires_at"] or row["expires_at"] > datetime.now(UTC)),
        )
        result.append(data)
    return dict(
        keys=result,
        mock=cfg.MOCK,
        models=list(s.models.values()),
        logging=cfg.LOG_PROMPTS,
        cache_ttl=cfg.TTL,
        actor=request.state.actor,
        role=request.state.role,
        backlog=await s.writer.depth(),
        delayed=s.writer.failed,
        dropped=0,
    )


def validate(s, p):
    if p.fallback_model and not p.fallback_chain:
        p.fallback_chain = [p.fallback_model]
    p.fallback_model = p.fallback_chain[0] if p.fallback_chain else None
    if (
        (
            p.expires_at
            and (not p.expires_at.tzinfo or p.expires_at <= datetime.now(UTC))
        )
        or not p.name.strip()
        or set(p.allowed_models) - s.models.keys()
        or set(p.fallback_chain) - set(p.allowed_models)
        or len(set(p.fallback_chain)) != len(p.fallback_chain)
    ):
        raise HTTPException(400, "invalid_key_policy")


@api.post("/keys", status_code=201)
async def create(request: Request, p: Policy):
    s = request.app.state
    validate(s, p)
    async with s.db.acquire() as db, db.transaction():
        key, token = await issue(db, s.r, p, s.journal)
        await audit(db, request.state.actor, "create", key)
    return dict(id=key, key=token)


async def change(request, key_id, p=None, rotate=False):
    s = request.app.state
    kid = str(key_id)
    journal = s.journal
    async with journal.lock(kid), s.db.acquire() as db, db.transaction():
        row = await db.fetchrow(
            "SELECT * FROM virtual_keys WHERE id=$1 FOR UPDATE", key_id
        )
        if not row:
            raise HTTPException(404, "unknown_key")
        auth = "auth:" + row["key_hash"]
        if not p and not rotate:
            # A tombstone must survive Redis restore or unavailability.
            await journal.policy(kid, None, "")
            await db.execute(
                "UPDATE virtual_keys SET is_active=false WHERE id=$1", key_id
            )
            await audit(db, request.state.actor, "revoke", kid)
            from redis.exceptions import RedisError

            try:
                await s.r.delete(auth)
            except RedisError:
                pass
            return {"revoked": True}
        if not row["is_active"]:
            raise HTTPException(409, "key_revoked")
        total = scope(key_id)["lifetime"]
        raw, revision, ledger = await s.r.mget([auth, total + ":revision", total])
        if (
            not raw
            or ledger is None
            or not revision
            or journal.fences.get(kid) != (digest(raw), revision)
        ):
            raise HTTPException(503, "missing_ledger")
        hashed = row["key_hash"]
        prefix = row["key_prefix"]
        result = {"updated": True}
        if rotate:
            p = Policy.model_validate(
                {field: row[field] for field in Policy.model_fields}
            )
            validate(s, p)
            token = "sk-guard-" + secrets.token_urlsafe(32)
            hashed = digest(token)
            prefix = token[:16]
            result = {"key": token, "id": kid}
        new_raw = policy_json(key_id, p)
        await journal.policy(kid, None, "")
        await s.r.delete(auth)
        await db.execute(
            """UPDATE virtual_keys SET name=$2,max_budget_usd=$3,budget_window=$4,rpm_limit=$5,
        tpm_limit=$6,allowed_models=$7,fallback_model=$8,fallback_chain=$9,expires_at=$10,
        concurrency_limit=$11,key_hash=$12,key_prefix=$13 WHERE id=$1""",
            key_id,
            p.name,
            p.max_budget_usd,
            p.budget_window,
            p.rpm_limit,
            p.tpm_limit,
            p.allowed_models,
            p.fallback_model,
            p.fallback_chain,
            p.expires_at,
            p.concurrency_limit,
            hashed,
            prefix,
        )
        await audit(db, request.state.actor, "rotate" if rotate else "edit", kid)
        await s.r.set("auth:" + hashed, new_raw)
    # Publish only after Postgres commits. Never revive a revoked key after a competing edit.
    async with journal.lock(kid):
        if await s.r.get("auth:" + hashed) == new_raw and await s.db.fetchval(
            "SELECT is_active FROM virtual_keys WHERE id=$1", key_id
        ):
            await journal.policy(kid, new_raw, revision)
        else:
            raise HTTPException(409, "policy_changed")
    return result


@api.post("/keys/{key_id}/rotate")
async def rotate_key(request: Request, key_id: UUID):
    return await change(request, key_id, rotate=True)


@api.get("/audit")
async def audits(request: Request):
    return [
        dict(row)
        for row in await request.app.state.db.fetch(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT 100"
        )
    ]


@api.put("/keys/{key_id}")
async def update(request: Request, key_id: UUID, p: Policy):
    validate(request.app.state, p)
    return await change(request, key_id, p)


@api.delete("/keys/{key_id}")
async def revoke(request: Request, key_id: UUID):
    return await change(request, key_id)


@api.get("/logs")
async def logs(
    request: Request,
    category: Literal["all", "blocked", "cache", "fallback", "errors"] = "all",
    key: UUID | None = None,
):
    rows = [
        dict(row)
        for row in await request.app.state.db.fetch(
            """SELECT l.*,v.name FROM request_logs l JOIN virtual_keys v ON v.id=l.virtual_key_id
 WHERE ($2::uuid IS NULL OR virtual_key_id=$2) AND CASE $1::text WHEN 'blocked' THEN status_code IN (403,429)
 WHEN 'cache' THEN cache_hit WHEN 'fallback' THEN fallback_used WHEN 'errors' THEN status_code>=400 ELSE true END
 ORDER BY l.created_at DESC LIMIT 100""",
            category,
            key,
        )
    ]

    for row in rows:
        if not cfg.LOG_PROMPTS or request.state.role != "admin" or not row["prompt"]:
            row["prompt"] = None
        else:
            row["prompt"] = request.app.state.journal.open(
                "prompt:" + str(row["request_id"]), row["prompt"]
            )
        if row["attempts"]:
            row["attempts"] = json.loads(row["attempts"])
    return rows


@api.get("/metrics")
async def metrics(request: Request, days: Literal["1", "7", "30"] = "7"):
    async with request.app.state.db.acquire() as db:
        start = await db.fetchval("SELECT now()-$1::int*interval '1 day'", int(days))
        summary = await db.fetchrow(
            """SELECT count(*) requests,coalesce(sum(cost_usd),0) spend,
    coalesce(sum(savings_usd),0) savings,count(*) FILTER(WHERE cache_hit) hits,
    count(*) FILTER(WHERE status_code=429) blocked,
    coalesce(percentile_cont(0.5) within group(order by total_latency_ms),0) p50,
    coalesce(percentile_cont(0.95) within group(order by total_latency_ms),0) p95
    FROM request_logs WHERE created_at>=$1""",
            start,
        )
        series = await db.fetch(
            """WITH buckets AS (SELECT generate_series(date_trunc($2,$1::timestamptz),now(),$3::text::interval) t)
    SELECT t,coalesce(sum(cost_usd),0) spend,coalesce(sum(prompt_tokens+completion_tokens),0) tokens FROM buckets
    LEFT JOIN request_logs ON created_at>=t AND created_at<t+$3::text::interval AND created_at>=$1 GROUP BY t ORDER BY t""",
            start,
            "hour" if days == "1" else "day",
            "1 hour" if days == "1" else "1 day",
        )
        by_model = await db.fetch(
            """WITH usage AS (
    SELECT a->>'model' model, (a->>'cost_nano')::numeric/1000000000 spend
    FROM request_logs CROSS JOIN LATERAL jsonb_array_elements(attempts) a WHERE created_at>=$1
    UNION ALL SELECT served_model,cost_usd FROM request_logs WHERE created_at>=$1 AND served_model IS NOT NULL
    AND coalesce(jsonb_array_length(attempts),0)=0)
    SELECT model,sum(spend) spend,count(*) requests FROM usage GROUP BY model ORDER BY spend DESC""",
            start,
        )
        return dict(
            **dict(summary),
            series=[dict(row) for row in series],
            models=[dict(row) for row in by_model],
        )
