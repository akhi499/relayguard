import os
import secrets
from decimal import Decimal
from pathlib import Path

if os.getenv("MOCK_UPSTREAM", "true").lower() not in ("true", "false"):
    raise RuntimeError("MOCK_UPSTREAM must be true or false")
MOCK = os.getenv("MOCK_UPSTREAM", "true").lower() == "true"
SEED = MOCK and os.getenv("SEED_DEMO", "true").lower() == "true"
DATABASE = os.getenv("DATABASE_URL", "postgresql://guard@127.0.0.1:55432/guard")
REDIS = os.getenv("REDIS_URL", "redis://127.0.0.1:56379/0")
TTL = int(os.getenv("CACHE_TTL") or ("300" if MOCK else "0"))
TTFT = float(os.getenv("TTFT_TIMEOUT", "10"))
FAILURES = int(os.getenv("CIRCUIT_FAILURES", "3"))
COOLDOWN = int(os.getenv("CIRCUIT_COOLDOWN", "30"))
if not (0 < TTFT <= 120 and FAILURES > 0 and COOLDOWN > 0 and TTL >= 0):
    raise RuntimeError("Invalid timeout, circuit breaker or cache configuration")
LOG_PROMPTS = os.getenv("LOG_PROMPTS", "false").lower() == "true"
SCALE = 10**9
RETENTION = int(os.getenv("LOG_RETENTION_DAYS", "30"))
RETRY_TTL = int(os.getenv("IDEMPOTENCY_TTL", "86400"))
MAX_BACKLOG = int(os.getenv("MAX_BACKLOG", "100000"))
if not (1 <= RETENTION <= 3650 and 3600 <= RETRY_TTL <= 604800 and MAX_BACKLOG >= 100):
    raise RuntimeError("Invalid retention or queue configuration")
PROVIDERS = {
    "openai": ("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "GEMINI_API_KEY",
    ),
    "anthropic": ("https://api.anthropic.com/v1/chat/completions", "ANTHROPIC_API_KEY"),
}


def admin_token():
    if not MOCK and ("demo-postgres@" in DATABASE or "demo-redis@" in REDIS):
        raise RuntimeError("Set unique database passwords for live mode")
    if not MOCK:
        from urllib.parse import urlsplit

        passwords = [urlsplit(x).password or "" for x in (DATABASE, REDIS)]
        if any(len(s) < 24 for s in passwords) or passwords[0] == passwords[1]:
            raise RuntimeError("Set unique random database secrets")
        return None
    token = os.getenv("ADMIN_TOKEN")
    if (
        token
        and len(token) >= 32
        and all(c.isalnum() or c in "-_" for c in token)
        and token.isascii()
    ):
        return token
    if token or not MOCK:
        raise RuntimeError(
            "Set ADMIN_TOKEN to a random URL-safe token of at least 32 characters"
        )
    path = Path(os.getenv("DEMO_TOKEN_FILE", "admin-token"))
    if not path.exists():
        with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    value = path.read_text().strip()
    if len(value) < 32:
        raise RuntimeError("Invalid local demo token")
    return value


def nano(value):
    return int(Decimal(str(value)) * SCALE)


def usd(value):
    return Decimal(value) / SCALE
