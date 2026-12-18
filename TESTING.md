# Verification and release gates

## Local evidence for 0.2.0-beta.1

All tests used simulated providers. They check gateway behavior, not LLM answer quality or real invoices.

### Docker Desktop

Engine 29.10.2 and Compose 5.8.1 built the API and UI images on Windows. The API, Nginx UI, PostgreSQL 16 and Redis 7 containers all passed their health checks. The backend suite ran separately with Python 3.13 in the built API image and dedicated databases.

| Check | Observed result |
| --- | --- |
| Backend suite | 43 passed in 19.68 seconds |
| HTTP concurrency through Nginx | 50 client threads started together. Five admitted and 45 rejected specifically for budget exhaustion |
| Accounting | 760 mock input tokens and 10 output tokens per success at $2.50 and $10 per million respectively. Five × $0.002 = $0.01. All 50 request IDs and statuses matched PostgreSQL, and the sum matched Redis |
| Recovery | After restarting Redis, the balance was unchanged and a repeated idempotency key replayed the original response without another charge |
| Streaming and access | Forced 429 routed to the fallback with one terminal SSE marker. Revoked key returned 401. Client port rejected admin routes |
| HTTPS | A temporary certificate verified the Nginx 1.30.9 client listener. Unauthenticated model discovery returned 401 and the admin path returned 404 |
| In-process benchmark inside Docker | 200 sequential calls, p50 33.37 ms and p95 50.87 ms. Single revocation sample 6.72 ms |

### Earlier Linux baseline

These measurements used Ubuntu under WSL with Python 3.12, local PostgreSQL 16, Redis 7 with append-only writes and fsync always, and an isolated Nginx installation.

| Check | Observed result |
| --- | --- |
| Backend suite | 43 passed, including the Python OpenAI SDK, streaming, deadlines, admission, accounting, replay, stale restore, MFA, encrypted data and outbox recovery |
| 1,000 concurrent in-process HTTP requests | Five at $0.002 admitted, 995 returned 429, total $0.01. Includes concurrency rejections |
| Sequential zero-delay stub, 200 timed calls | Final run p50 6.77 ms, p95 10.63 ms. A run during other activity reached 14.67 ms p95 |
| Single revocation timing | 5.35 ms in the final benchmark. This is a sample, not an SLA |
| Five-minute soak | 1,844 requests with every tenth request streamed. Sampled RSS 74–75 MiB. One queued event at the final sample |
| Live configuration with fake transport | Console enrollment, TOTP login, virtual key issuance and usage settlement passed. Redis downtime returned 503, AOF restart preserved spend, retry replay and revocation worked |
| Local integration | Both Compose configurations validated. Linux API, Nginx, unbuffered fallback SSE, TLS using a temporary certificate and private admin route checks passed outside containers |
| Frontend | TypeScript and Vite production build passed. Browser checks covered login, overview charts, audit history, API reference, logout and standalone budget simulation |

**Still open.** Docker exceeded the sub-10 ms latency target. The benchmark includes in-process HTTP, authorization, Redis and local durability, excluding Nginx, TLS and real provider requests. The larger concurrency test does not measure 1,000 network clients. Check the current CI run for image scans and browser jobs. The full 24-hour soak, provider invoice comparisons, independent assessment and target-host restore drills remain unverified. The short soak did not reach the ten-minute memory baseline. Treat this as a controlled beta.

## Repeat the checks

Use disposable services only. Keep production credentials out of the test environment. From a clean checkout with a current Docker Compose installation and the default ports free, run

```sh
docker compose config --quiet
docker compose -f docker-compose.yml -f deploy/https.yml config --quiet
docker compose up --build --wait
python backend/smoke.py
docker compose down
```

Set `TEST_COMPOSE_RESTART=1` for the smoke test only on a disposable default demo stack. This restarts its Redis container, asserts equal balances before and after, and verifies replay. The smoke test needs seeded mock data and the default demo credential file. CI also checks pinned Python dependencies, production npm dependencies and fixable high or critical image findings. Review all findings and base image updates, including issues that have no fix.

For direct backend tests, run from `backend/` with a clean Linux Python 3.12 or 3.13 virtual environment. Set `DATABASE_URL` and `REDIS_URL` to newly created disposable PostgreSQL and Redis databases. Select a fresh local `STATE_DIR` per test deployment and export `TEST_GATEWAY=1`, `MOCK_UPSTREAM=true` and `SEED_DEMO=false`. Configure Redis with the same durability as the shipped stack for comparable latency.

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
ruff check .
ruff format --check .
python -m pytest -q -s
python benchmark.py
python soak.py --seconds 86400
```

The soak runner emits JSON once per minute. It stops on an unexpected HTTP error, unclean SSE, worker failure, backlog over 1,000 or sampled RSS growth over 128 MiB relative to its first post-warmup sample. Ensure disk space for a full day of logs. Investigate any sustained growth even below these thresholds. Run `npm ci --ignore-scripts` and `npm run build` in `frontend/` for a clean UI build.

## Before paid production traffic

- Test from the actual client network through TLS, including 1,000 simultaneous clients, slow streams and disconnects. Measure p50, p95 and p99 overhead against a direct stub. Track edge and gateway rejections separately. Repeat with target storage. Keep synchronous durability enabled.
- On an isolated copy, exercise database loss, Redis restart, stale snapshot detection, disk pressure, process death during a stream and clean backup restoration. Confirm an unavailable ledger never authorizes paid dispatch. Reconcile any uncertain or missing attempts before reopening.
- Follow [SECURITY.md](SECURITY.md) and obtain explicit approval for charges. In a separate client environment with httpx installed, set `RELAYGUARD_URL` and `RELAYGUARD_KEY` to a restricted disposable virtual key and the trusted HTTPS endpoint. Run `python backend/pilot.py --allow-billing MODEL_ID` once per reviewed model. This sends two potentially billable synthetic requests per model. Compare the reported request IDs, token detail, cached input, reasoning, long-context tier and calculated costs with provider records. Include separate tests of tools, fallback, partial streams and count mode if enabled.
- Commission an independent security review of the release and deployment. Confirm backup access, alert delivery, incident ownership, key rotation and the private disclosure channel. Record the exact image digests and results before expanding the pilot.
