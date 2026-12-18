"""All costs use integer nanodollars. Never reconstruct a missing ledger from delayed logs."""

import hashlib
import json
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from .config import nano, usd


class Policy(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$")
    max_budget_usd: Decimal = Field(gt=0, le=100000, decimal_places=9)
    budget_window: Literal["daily", "monthly", "lifetime"] = "daily"
    rpm_limit: int = Field(default=60, ge=1, le=100000)
    tpm_limit: int = Field(default=2000000, ge=1, le=100000000)
    allowed_models: list[str] = Field(min_length=1, max_length=64)
    fallback_chain: list[str] = Field(default_factory=list, max_length=4)
    fallback_model: str | None = None
    expires_at: datetime | None = None
    concurrency_limit: int = Field(default=64, ge=1, le=512)


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def scope(key_id, at=None):
    now = at or datetime.now(UTC)
    base = f"key:{{{key_id}}}:"
    return dict(
        daily=base + now.strftime("%Y%m%d"),
        monthly=base + now.strftime("%Y%m"),
        lifetime=base + "total",
    )


def policy_json(key_id, p):
    return json.dumps(
        dict(id=str(key_id), version=secrets.token_hex(8), **p.model_dump(mode="json"))
    )


async def issue(db, r, p, journal):
    key_id = uuid4()
    token = "sk-guard-" + secrets.token_urlsafe(32)
    hashed = digest(token)
    await db.execute(
        """INSERT INTO virtual_keys(id,key_hash,key_prefix,name,max_budget_usd,budget_window,rpm_limit,tpm_limit,allowed_models,fallback_model,fallback_chain,expires_at,concurrency_limit)
 VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)""",
        key_id,
        hashed,
        token[:16],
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
    )
    raw = policy_json(key_id, p)
    revision = secrets.token_hex(16)
    await journal.policy(key_id, raw, revision)
    async with r.pipeline(transaction=True) as pipe:
        windows = scope(key_id)
        pipe.mset({k: 0 for k in windows.values()})
        pipe.hset(
            windows["lifetime"] + ":windows",
            mapping={"day": windows["daily"], "month": windows["monthly"]},
        )
        pipe.expire(windows["daily"], 259200)
        pipe.expire(windows["monthly"], 3456000)
        pipe.set(windows["lifetime"] + ":revision", revision)
        pipe.set("auth:" + hashed, raw)
        await pipe.execute()
    return key_id, token


# Reserve across all windows so changing policy cannot reset spend. Separate
# buckets hold available requests and tokens. Redis TIME is common to replicas.
RESERVE = """
if redis.call('GET',KEYS[1]) ~= ARGV[1] then return 'invalid_api_key' end
if redis.call('EXISTS',KEYS[6])==1 then return 'ok' end
if redis.call('GET',KEYS[8])~=ARGV[9] then return 'ledger_unavailable' end
if not redis.call('GET',KEYS[4]) then return 'ledger_unavailable' end
local w=redis.call('HMGET',KEYS[7],'day','month')
if not w[1] or not w[2] then return 'ledger_unavailable' end
for i=1,2 do
 if w[i]>KEYS[i+1] then return 'ledger_unavailable' end
 if w[i]==KEYS[i+1] and redis.call('EXISTS',KEYS[i+1])==0 then return 'ledger_unavailable' end
end
local cost, cap, rpm, tpm, tokens = unpack({tonumber(ARGV[2]),tonumber(ARGV[3]),tonumber(ARGV[4]),tonumber(ARGV[5]),tonumber(ARGV[6])})
local spent=tonumber(redis.call('GET',KEYS[tonumber(ARGV[7])]) or '0')
if spent>=cap or spent+cost>cap then return 'budget_exceeded' end
local now=redis.call('TIME')
if tonumber(ARGV[10])>0 and tonumber(now[1])>=tonumber(ARGV[10]) then return 'invalid_api_key' end
local ms=tonumber(now[1])*1000+math.floor(tonumber(now[2])/1000)
local b=redis.call('HMGET',KEYS[5],'ms','requests','tokens')
local elapsed=math.max(0,ms-tonumber(b[1] or ms))/60000
local req=math.min(rpm,tonumber(b[2] or rpm)+elapsed*rpm)
local tok=math.min(tpm,tonumber(b[3] or tpm)+elapsed*tpm)
local count=tonumber(ARGV[8])
if req<count then return 'rpm_exceeded' end
if tok<tokens then return 'tpm_exceeded' end
redis.call('HSET',KEYS[5],'ms',ms,'requests',req-count,'tokens',tok-tokens)
redis.call('EXPIRE',KEYS[5],120)
for i=2,4 do redis.call('INCRBY',KEYS[i],ARGV[2]) end
redis.call('HSET',KEYS[7],'day',KEYS[2],'month',KEYS[3])
redis.call('EXPIRE',KEYS[2],259200)
redis.call('EXPIRE',KEYS[3],3456000)
redis.call('SET',KEYS[8],KEYS[6])
redis.call('SET',KEYS[6],'1','EX',600)
return 'ok'
"""
SETTLE = """
if redis.call('EXISTS',KEYS[6])==0 then return 0 end
for i=2,4 do
 if redis.call('EXISTS',KEYS[i])==0 then return 0 end
end
for i=2,4 do redis.call('INCRBY',KEYS[i],ARGV[1]) end
if redis.call('EXISTS',KEYS[5])==1 then
 redis.call('HINCRBYFLOAT',KEYS[5],'tokens',ARGV[2])
end
redis.call('DEL',KEYS[6])
return 1
"""


class Hold:
    def __init__(self, r, auth, raw, p, cost, tokens):
        windows = scope(p["id"])
        self.keys = [
            auth,
            *windows.values(),
            windows["lifetime"] + ":rate",
            "hold:" + str(uuid4()),
            windows["lifetime"] + ":windows",
            windows["lifetime"] + ":revision",
        ]
        self.args = [
            raw,
            cost,
            nano(p["max_budget_usd"]),
            p["rpm_limit"],
            p["tpm_limit"],
            tokens,
            2 + list(windows).index(p["budget_window"]),
        ]
        self.r = r
        self.cost = cost
        self.tokens = tokens
        self.key = p["id"]
        self.expires = (
            int(datetime.fromisoformat(p["expires_at"]).timestamp())
            if p.get("expires_at")
            else 0
        )

    async def reserve(self, journal, event, first=True):
        async with journal.lock(self.key):
            if not journal.valid(self.key, self.args[0]):
                return "invalid_api_key"
            previous = journal.fences[self.key][1]
            result = await self.r.register_script(RESERVE)(
                keys=self.keys, args=[*self.args, int(first), previous, self.expires]
            )
            if result == "ok" and previous != self.keys[5]:
                await journal.advance(
                    self.key, self.args[0], previous, self.keys[5], event
                )
            return result

    async def settle(self, cost, tokens):
        return await self.r.register_script(SETTLE)(
            keys=self.keys, args=[cost - self.cost, self.tokens - tokens]
        )


async def spends(r, rows):
    if not rows:
        return []
    values = await r.mget([scope(row["id"])[row["budget_window"]] for row in rows])
    return [usd(int(val or 0)) for val in values]
