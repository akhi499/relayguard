"""Local self-hosted setup. No keys or telemetry are sent to the project authors."""

import argparse
import os
import secrets
import socket
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument(
    "--prepare-live",
    action="store_true",
    help="Generate .env.live and an expired example rate card without starting services",
)
args = parser.parse_args()

if args.prepare_live:
    env = root / ".env.live"
    rates = root / "rates.json"
    if env.exists() or rates.exists():
        raise SystemExit(
            "Existing .env.live or rates.json. Refusing to overwrite local configuration."
        )
    with open(os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(
            "MOCK_UPSTREAM=false\nSEED_DEMO=false\nLOG_PROMPTS=false\nCACHE_TTL=0\nRATES_PATH=./rates.json\n"
        )
        f.writelines(
            k + "=" + secrets.token_urlsafe(32) + "\n"
            for k in ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "DATA_KEY")
        )
        f.write("OPENAI_API_KEY=\nGEMINI_API_KEY=\nANTHROPIC_API_KEY=\n")
    rates.write_bytes((root / "backend/rates.example.json").read_bytes())
    print(
        "Keep .env.live private. Review rates.json and follow the live checklist in SECURITY.md."
    )
else:
    # Force mock mode even if a developer's shell has live credentials configured.
    env = {
        **os.environ,
        "MOCK_UPSTREAM": "true",
        "SEED_DEMO": "true",
        "LOG_PROMPTS": "false",
        "ADMIN_TOKEN": "",
        "POSTGRES_PASSWORD": "demo-postgres",
        "REDIS_PASSWORD": "demo-redis",
        "DATA_KEY": "",
        "OPENAI_API_KEY": "",
        "GEMINI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "RATES_PATH": "./backend/rates.example.json",
        "CACHE_TTL": "300",
    }
    for key, default in (("UI_PORT", 8080), ("API_PORT", 8000)):
        port = int(os.getenv(key, default))
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                if key in os.environ:
                    raise SystemExit(f"{key} is already in use")
                sock.bind(("127.0.0.1", 0))
            env[key] = str(sock.getsockname()[1])
    command = ["docker", "compose", "-p", "relayguard-demo", "-f", "docker-compose.yml"]

    def compose(*params):
        subprocess.run([*command, *params], env=env, cwd=root, check=True)

    compose("up", "-d", "--build", "--wait", "--wait-timeout", "150")
    print(f"Client base URL http://127.0.0.1:{env['API_PORT']}/v1")
    print(
        f"Open http://127.0.0.1:{env['UI_PORT']} and use this local demo token",
        flush=True,
    )
    compose("exec", "-T", "proxy-api", "cat", "/tmp/admin-token")
    print("To stop, run docker compose -p relayguard-demo down")
