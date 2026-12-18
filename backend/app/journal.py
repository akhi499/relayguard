"""Independent, single-node admission checkpoints and an encrypted transactional outbox."""

import asyncio
import base64
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config as cfg
from .guardrails import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS policies(id TEXT PRIMARY KEY, policy TEXT NOT NULL, revision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, body TEXT NOT NULL, ready INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ready_events ON outbox(ready);
CREATE TABLE IF NOT EXISTS retries(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, request TEXT NOT NULL, expires INTEGER NOT NULL, reply TEXT);
CREATE INDEX IF NOT EXISTS expiry ON retries(expires);
CREATE TABLE IF NOT EXISTS identity(name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Journal:
    def __init__(self):
        root = Path(os.getenv("STATE_DIR", ".state"))
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root = root
        self.file = (root / "single-instance.lock").open("a+b")
        if os.name == "nt":
            import msvcrt

            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        secret = os.getenv("DATA_KEY")
        if not secret:
            if not cfg.MOCK:
                raise RuntimeError("Set DATA_KEY for live mode")
            path = root / "demo.key"
            if not path.exists():
                with open(
                    os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
                ) as fp:
                    fp.write(os.urandom(32))
            raw = path.read_bytes()
        else:
            raw = base64.urlsafe_b64decode(secret + "===")
        if len(raw) != 32:
            raise RuntimeError("DATA_KEY must encode 32 random bytes")
        self.cipher = AESGCM(raw)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="journal")
        self.locks = [asyncio.Lock() for _ in range(256)]
        self.conn = sqlite3.connect(
            root / "gateway.db", check_same_thread=False, timeout=2
        )
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.executescript(SCHEMA)
        with self.conn as db:
            for name, value in (("key", digest(raw.hex())), ("mode", str(cfg.MOCK))):
                db.execute("INSERT OR IGNORE INTO identity VALUES(?,?)", (name, value))
                if (
                    db.execute(
                        "SELECT value FROM identity WHERE name=?", (name,)
                    ).fetchone()[0]
                    != value
                ):
                    raise RuntimeError(
                        "Journal encryption key or deployment mode changed"
                    )
            # A request whose worker died has an uncertain upstream bill. Never replay it.
            db.execute("UPDATE outbox SET ready=1 WHERE ready=0")
        self.fences = {
            k: (p, v) for k, p, v in self.conn.execute("SELECT * FROM policies")
        }

    def lock(self, key):
        return self.locks[hash(str(key)) % 256]

    def seal(self, purpose, data):
        iv = os.urandom(12)
        encoded = json.dumps(
            data, default=str, ensure_ascii=True, separators=(",", ":")
        ).encode()
        return base64.urlsafe_b64encode(
            iv + self.cipher.encrypt(iv, encoded, purpose.encode())
        ).decode()

    def open(self, purpose, data):
        b = base64.urlsafe_b64decode(data)
        return json.loads(self.cipher.decrypt(b[:12], b[12:], purpose.encode()))

    def _run(self, fn, args):
        with self.conn as db:
            return fn(db, *args)

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(
            self.pool, self._run, fn, args
        )

    async def close(self):
        await asyncio.get_running_loop().run_in_executor(self.pool, self.conn.close)
        self.pool.shutdown()
        self.file.close()

    async def policy(self, key, raw, revision):
        key = str(key)
        p = digest(raw) if raw else ""
        self.fences.pop(key, None)
        await self.run(
            lambda db: db.execute(
                "INSERT OR REPLACE INTO policies VALUES(?,?,?)", (key, p, revision)
            )
        )
        self.fences[key] = (p, revision)

    def valid(self, key, raw):
        return self.fences.get(str(key), (None, None))[0] == digest(raw)

    async def advance(self, key, raw, previous, revision, event):
        msg = self.seal("event:" + str(event["request_id"]), event)

        def checkpoint(db):
            if (
                db.execute(
                    "UPDATE policies SET revision=? WHERE id=? AND policy=? AND revision=?",
                    (revision, key, digest(raw), previous),
                ).rowcount
                != 1
            ):
                raise sqlite3.IntegrityError("stale admission")
            db.execute(
                "INSERT OR REPLACE INTO outbox VALUES(?,?,0)",
                (str(event["request_id"]), msg),
            )

        await self.run(checkpoint)
        self.fences[key] = (digest(raw), revision)

    async def claim(self, key, fingerprint, request):
        now = int(time.time())

        def check(db):
            db.execute("DELETE FROM retries WHERE expires<=?", (now,))
            existing = db.execute(
                "SELECT fingerprint,request,reply FROM retries WHERE id=?", (key,)
            ).fetchone()
            if not existing:
                db.execute(
                    "INSERT INTO retries VALUES(?,?,?,?,NULL)",
                    (key, fingerprint, request, now + cfg.RETRY_TTL),
                )
            return existing

        return await self.run(check)

    async def finish(self, event, idem=None, replay=None):
        rid = str(event["request_id"])
        body = self.seal("event:" + rid, event)
        reply = self.seal("replay:" + idem, replay) if idem and replay else None

        def commit(db):
            db.execute("INSERT OR REPLACE INTO outbox VALUES(?,?,1)", (rid, body))
            if reply:
                db.execute(
                    "UPDATE retries SET reply=? WHERE id=? AND request=?",
                    (reply, idem, rid),
                )

        await self.run(commit)
