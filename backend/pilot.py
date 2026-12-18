"""Opt-in paid provider conformance check. No provider credentials required by this client."""

import argparse
import json
import os
from uuid import uuid4

import httpx


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--allow-billing", action="store_true", required=True)
    p.add_argument("models", nargs="+")
    args = p.parse_args()
    base = os.getenv("RELAYGUARD_URL", "http://127.0.0.1:8000/v1")
    if not (base.startswith("https://") or base == "http://127.0.0.1:8000/v1"):
        raise SystemExit("Use HTTPS or the local client port")
    with httpx.Client(
        base_url=base,
        headers={"Authorization": "Bearer " + os.environ["RELAYGUARD_KEY"]},
        timeout=90,
        trust_env=False,
    ) as client:
        for model in args.models:
            for stream in (False, True):
                h = {"Idempotency-Key": uuid4().hex, "Cache-Control": "no-cache"}
                data = dict(
                    model=model,
                    stream=stream,
                    max_completion_tokens=64,
                    messages=[dict(role="user", content="Reply with OK")],
                )
                with client.stream(
                    "POST", "chat/completions", headers=h, json=data
                ) as res:
                    if not res.is_success or res.headers.get("x-proxy-fallback"):
                        raise SystemExit(
                            f"{model} failed or used fallback. Check the inspector."
                        )
                    rid = res.headers["x-request-id"]
                    if stream:
                        usage = None
                        done = False
                        for line in res.iter_lines():
                            if not line.startswith("data: "):
                                continue
                            if line == "data: [DONE]":
                                done = True
                                break
                            event = json.loads(line[6:])
                            if "error" in event:
                                raise SystemExit("Interrupted SSE")
                            usage = event.get("usage") or usage
                        if not done:
                            raise SystemExit("No SSE end marker")
                    else:
                        usage = json.loads(res.read()).get("usage")
                if not usage:
                    raise SystemExit("Missing usage. Check the retained reservation.")
                print(
                    json.dumps(
                        {
                            "model": model,
                            "stream": stream,
                            "id": rid,
                            "input": usage["prompt_tokens"],
                            "output": usage["completion_tokens"],
                        }
                    )
                )


if __name__ == "__main__":
    main()
