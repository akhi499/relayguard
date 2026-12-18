"""Named operator accounts. Provision only from the trusted host console."""

import argparse
import asyncio
import base64
import os
import re
import secrets
import time

import asyncpg
import pyotp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import config as cfg
from .guardrails import digest

api = APIRouter(prefix="/admin")


def wrap(name, value):
    box = AESGCM(base64.urlsafe_b64decode(os.environ["DATA_KEY"] + "==="))
    iv = secrets.token_bytes(12)
    return base64.urlsafe_b64encode(
        iv + box.encrypt(iv, value.encode(), ("otp:" + name).encode())
    ).decode()


def unwrap(name, data):
    box = AESGCM(base64.urlsafe_b64decode(os.environ["DATA_KEY"] + "==="))
    raw = base64.urlsafe_b64decode(data)
    return box.decrypt(raw[:12], raw[12:], ("otp:" + name).encode()).decode()


async def audit(db, actor, action, subject):
    await db.execute(
        "INSERT INTO audit_log(actor,action,subject) VALUES($1,$2,$3)",
        actor,
        action,
        str(subject),
    )


def demo(request):
    s = request.app.state
    return s.token and secrets.compare_digest(
        request.headers.get("authorization", "").encode(),
        ("Bearer " + s.token).encode(),
    )


async def admin(request: Request):
    if demo(request):
        request.state.actor, request.state.role = "demo", "admin"
        return
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "invalid_session")
    row = await request.app.state.db.fetchrow(
        """SELECT name,role FROM sessions JOIN operators ON name=operator
        WHERE digest=$1 AND expires>now() AND enabled""",
        digest(auth[7:]),
    )
    if not row:
        raise HTTPException(401, "invalid_session")
    request.state.actor, request.state.role = row["name"], row["role"]
    if row["role"] != "admin" and request.method != "GET":
        raise HTTPException(403, "admin_required")


class Login(BaseModel, extra="forbid"):
    otp: str = Field(default="", max_length=6)


@api.post("/session")
async def login(request: Request, body: Login):
    s = request.app.state
    if demo(request):
        return {"session": s.token}
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or len(auth) > 160:
        raise HTTPException(401, "invalid_credentials")
    key = digest(auth[7:])
    row = await s.db.fetchrow(
        "SELECT name,otp_secret FROM operators WHERE token_hash=$1 AND enabled", key
    )
    if not row:
        raise HTTPException(401, "invalid_credentials")
    name = row["name"]
    blocked = await s.r.eval(
        """local n=redis.call('INCR',KEYS[1])
    if n==1 then redis.call('EXPIRE',KEYS[1],60) end
    return n""",
        1,
        "login:" + key,
    )
    if blocked > 5:
        raise HTTPException(429, "login_throttled")
    now = int(time.time())
    if not body.otp.isascii() or not pyotp.TOTP(unwrap(name, row["otp_secret"])).verify(
        body.otp, for_time=now
    ):
        await audit(s.db, name, "invalid_otp", name)
        raise HTTPException(401, "invalid_credentials")
    token = secrets.token_urlsafe(32)
    async with s.db.acquire() as db, db.transaction():
        if not await db.fetchval(
            "UPDATE operators SET last_step=$2 WHERE token_hash=$1 AND last_step<$2 AND enabled RETURNING name",
            key,
            now // 30,
        ):
            raise HTTPException(401, "invalid_credentials")
        await db.execute("DELETE FROM sessions WHERE expires<=now()")
        await db.execute(
            "INSERT INTO sessions VALUES ($1,$2,now()+interval '30 minutes')",
            digest(token),
            name,
        )
        await audit(db, name, "login", name)
    return {"session": token}


@api.delete("/session")
async def logout(request: Request):
    if not demo(request):
        await request.app.state.db.execute(
            "DELETE FROM sessions WHERE digest=$1",
            digest(request.headers.get("authorization", "")[7:]),
        )
    return {"ok": True}


async def provision():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("create", "disable", "rotate"))
    parser.add_argument("name")
    parser.add_argument("--role", choices=("admin", "viewer"), default="viewer")
    args = parser.parse_args()
    if cfg.MOCK or not re.fullmatch(r"[a-zA-Z0-9._-]{1,50}", args.name):
        raise SystemExit("Use live mode and a simple account identifier")
    db = await asyncpg.connect(cfg.DATABASE)
    try:
        token = secrets.token_urlsafe(36)
        otp = pyotp.random_base32()
        async with db.transaction():
            if args.action == "create":
                await db.execute(
                    "INSERT INTO operators(name,role,token_hash,otp_secret) VALUES($1,$2,$3,$4)",
                    args.name,
                    args.role,
                    digest(token),
                    wrap(args.name, otp),
                )
            elif args.action == "rotate":
                if not await db.fetchval(
                    "UPDATE operators SET token_hash=$2,otp_secret=$3,last_step=0 WHERE name=$1 AND enabled RETURNING name",
                    args.name,
                    digest(token),
                    wrap(args.name, otp),
                ):
                    raise SystemExit("No active account")
            else:
                if not await db.fetchval(
                    "UPDATE operators SET enabled=false WHERE name=$1 RETURNING name",
                    args.name,
                ):
                    raise SystemExit("No account")
            await db.execute("DELETE FROM sessions WHERE operator=$1", args.name)
            await audit(db, "local-console", "account_" + args.action, args.name)
        if args.action != "disable":
            import qrcode

            qr = qrcode.QRCode(border=2)
            qr.add_data(
                pyotp.TOTP(otp).provisioning_uri(
                    name=args.name, issuer_name="Relayguard"
                )
            )
            qr.print_ascii(invert=True)
            print(
                "Scan the QR in your authenticator. Store this personal token separately."
            )
            print(token)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(provision())
