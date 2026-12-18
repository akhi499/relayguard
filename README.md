# Relayguard

**Self-hosted beta · MIT · One host, one proxy worker**

Put a spending limit on each AI app, inspect usage and stop runaway requests. Relayguard exposes an OpenAI-compatible **Chat Completions subset** with streaming, per-key model policies, fallbacks and a private React dashboard.

![Illustration of a ten-cent limit accepting five simulated calls and blocking the rest](docs/demo.gif)

Open [the offline simulator](site/index.html) locally to try a budget without connecting to a provider. The full dashboard connects to the proxy and includes its own mock traffic generator.

## Does the cap hold under concurrency?

In a Docker Compose run, 50 concurrent HTTP requests competed for a **$0.01 lifetime budget**. Each mock completion cost $0.002. Five requests succeeded and 45 returned HTTP 429 with `budget_exceeded`. All 50 request IDs and statuses matched the PostgreSQL logs. The sum of logged costs and the Redis balance both came to $0.01.

To reproduce this after starting the demo, run `python backend/smoke.py` from the project root. The [test](backend/smoke.py) also forces a primary model failure, checks streaming fallback and verifies revocation. See [the test report](TESTING.md) for methodology and limitations.

## Start locally

Install a current Docker Engine with Compose v2 or Docker Desktop, plus Python 3.11 or newer. Extract the source archive, open the directory containing this README and run

```sh
python bootstrap.py
```

This builds four containers in the `relayguard-demo` project, forces mock providers and prints a private demo token and loopback URLs. The defaults are [dashboard](http://127.0.0.1:8080) and [client API](http://127.0.0.1:8000/v1/models). If either port is busy the script chooses another port. Follow the printed URLs. Use environment variables `UI_PORT` and `API_PORT` to choose ports explicitly.

1. Paste the demo token in **Admin token**. Leave the authenticator code empty. The demo includes seven days of synthetic data. Treat it as disposable.
2. In **Playground**, run the loop simulation. With 20 requests at $0.002 each, 10 should succeed and 10 should return HTTP 429 under the $0.02 cap. The temporary key is revoked after the run.
3. In **Virtual keys**, create a key with `gpt-4o` and optionally `gemini-2.5-flash` as fallback. Save the new virtual key immediately. Use it in **API** to try the two endpoints.
4. Inspect spend and attempts in **Requests**, then rotate or revoke the key. The old token should receive HTTP 401.

To retrieve the demo token again or stop the demo while preserving data, use

```sh
docker compose -p relayguard-demo exec proxy-api cat /tmp/admin-token
docker compose -p relayguard-demo down
```

Docker-only quickstart with default ports is `docker compose up --build --wait` followed by the token command. Do not expose the demo to other people. Give testers their own copy of this project.

## Connect an app

Set `RELAYGUARD_KEY` securely on the application server. Set `RELAYGUARD_URL` to the printed client base URL, including `/v1`. Never give clients the operator token or upstream credentials. See the [Python SDK](examples/client.py) and [Node.js](examples/client.mjs) examples.

```python
import os
from uuid import uuid4
from openai import OpenAI

client = OpenAI(
    base_url=os.environ["RELAYGUARD_URL"],
    api_key=os.environ["RELAYGUARD_KEY"],
    max_retries=0,
)
request_id = str(uuid4())
stream = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Explain token limits briefly."}],
    max_completion_tokens=64,
    stream=True,
    extra_headers={"Idempotency-Key": request_id},
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
```

Use the console's **API** page to send non-streaming calls and inspect headers. See the [HTTP contract](docs/API.md) for retries, cache behavior, supported fields and errors.

## Before using real money

Follow the [live deployment checklist and recovery guide](SECURITY.md). Run `python bootstrap.py --prepare-live` to generate independent secrets and an intentionally expired example pricing file. This command starts no services. Live mode requires a reviewed catalog, provider credentials, named accounts and MFA. Keep provider-side spending controls in place.

The gateway enforces reservations calculated from operator-supplied prices and model ceilings. An incorrect price, an unmodeled fee or an upstream usage discrepancy can make the invoice differ. Missing usage can leave more money reserved than a provider billed. Verify each model against actual billing before expanding access.

## Architecture & Tradeoffs

```text
Application --> Nginx /v1 --> FastAPI --> approved provider HTTPS endpoint
                                 |  |
                       Redis Lua |  +--> SQLite journal --> batch worker --> PostgreSQL
                                 |
Private browser --> Nginx /admin +--> account, key and reporting APIs
```

**Atomic admission.** The proxy hashes the virtual key, loads its policy from Redis and checks the local policy fingerprint. A Lua script verifies the policy, expiry, ledger revision, UTC budget and RPM/TPM token buckets before debiting the maximum modeled charge. Every key tracks all three spending windows to preserve balances across policy changes. With $0.01 left and 50 concurrent requests reserving $0.002 each, only five fit. The check and debit execute together. Each fallback needs a new reservation. The first attempt consumes one RPM unit. Integer nanodollars avoid rounding a fractional cent to zero.

**Recovery and settlement.** Each admission advances a random Redis revision and must checkpoint the matching revision plus an encrypted pending event on separate local durable storage before dispatch. A stale Redis snapshot fails the next debit. Valid usage releases excess budget and tokens against a unique receipt. An uncertain timeout or incomplete stream keeps its reservation. A lost checkpoint can stop a key pending reconciliation. A coordinated rollback of all stores cannot be detected locally.

**Streaming.** The proxy holds a bounded prefix until the first content or tool delta, measures TTFT and forwards SSE incrementally with Nginx buffering disabled. It asks for final usage and records it as the stream ends. It never splices a second model into a stream after output begins. Missing usage falls back to display estimates when possible. Estimates cannot authorize refunds.

**PostgreSQL isolation.** The hot path waits for Redis and local SQLite durability. A background worker writes batches of up to 250 to PostgreSQL using unique request IDs. The worker retries outages with backoff and acknowledges only committed events. Existing client keys can continue during a temporary PostgreSQL outage until the queue threshold is reached. Administration and reporting depend on PostgreSQL. On restart, unfinished events are marked uncertain. Disk latency matters for this design.

**Privacy and trust.** Random virtual keys and operator tokens are stored as SHA-256 digests with short virtual key prefixes for identification. Provider keys stay in server environment variables. Upstream destinations are fixed. Prompt logging defaults off. AES-GCM protects the local event payload, optional logged prompts, cached and replayable responses, and MFA secrets. Administrators control all keys on the installation. Use separate installations for distinct trust domains.

## Verification and releases

See [test evidence and remaining release gates](TESTING.md), [contributing](CONTRIBUTING.md), [changes](CHANGELOG.md) and [license](LICENSE). This beta targets controlled self-hosted testing. Validation against Docker images, real provider bills and your target hardware is required before a paid production rollout.
