# Security and operations

## Supported scope

Run this beta on **one trusted, patched host with one worker**. Keep the Docker daemon, host accounts, local network, database credentials, deployment files, volumes and backups inside the trust boundary. Anyone with Docker access can obtain provider secrets. Admins can issue keys for every configured model. Viewers see operational metadata across all keys. This deployment provides no isolation between mutually untrusted tenants.

Use a current Docker release. Check the [Docker port publishing guidance](https://docs.docker.com/engine/network/port-publishing/) and confirm actual reachability after deployment. The Compose file publishes only loopback HTTP ports by default. Avoid shared or untrusted hosts. Do not bind the dashboard or the raw Python service publicly. Keep admin traffic local or access it through an authenticated SSH tunnel. Follow [OWASP REST guidance](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html) for HTTPS and credential handling.

## Private reports

Use **Security → Report a vulnerability** in the source repository if enabled. Otherwise contact the repository owner privately to agree on a secure channel. Never include live secrets, logs, prompts, personal data or working exploit details in public issues. Report the affected version, impact and a minimal reproduction with synthetic inputs. Before distributing a fork, enable private vulnerability reporting and publish a monitored contact.

## Live deployment checklist

1. Complete the [test plan](TESTING.md). Use a new project and empty named volumes. Version 0.1 keys lack independent checkpoints and cannot safely be imported. Reconcile prior usage and reissue keys with only their remaining allowance. Keep the old installation disconnected. Stop any demo using the desired ports.
2. Run `python bootstrap.py --prepare-live`. The script refuses to replace existing files. Protect `.env.live` with owner-only permissions or an equivalent Windows ACL. Remove stale shell overrides. Compose environment variables can override an env file. Use a separate, randomly generated secret for each store. The generated DATA_KEY encodes 32 bytes. Back it up separately from the data. Do not regenerate it on restart.
3. Add only the required provider credentials in `.env.live`. Set the smallest provider permissions and financial limits available. Keep `MOCK_UPSTREAM=false`, `SEED_DEMO=false`, `LOG_PROMPTS=false` and `CACHE_TTL=0`. Use the model IDs and prices verified for your account as described below. Never paste provider credentials in the dashboard or a URL.
4. Start the private services and enroll an administrator from a confidential terminal.

```sh
docker compose --env-file .env.live -p relayguard-live up -d --build --wait
docker compose --env-file .env.live -p relayguard-live exec proxy-api python -m app.operators create alice --role admin
```

Scan the displayed QR with a TOTP app. Keep the personal token in a separate password manager. Avoid recorded terminals. Sign in at the loopback dashboard using the token and current six-digit code. Codes are single use and the host clock must be synchronized. Sessions expire after 30 minutes. The browser keeps the session in memory only. Sign out explicitly to invalidate it on the server. There is no demo master token in live mode.

5. Create a short-lived, single-model key with a small lifetime budget sufficient for one full reservation. Test with synthetic text, then compare usage, tier, charges and upstream model with provider records. Repeat with streaming and every approved fallback. A fallback sends the same prompt to another model, possibly another company. Obtain approval for these destinations before enabling a chain.
6. Test revocation, backup restoration and alerts. Expose only the client API to authorized clients over TLS. Keep your first rollout small.

### Manage operators and virtual keys

Use the same Compose prefix as above. Run the following commands only for the intended account.

```sh
docker compose --env-file .env.live -p relayguard-live exec proxy-api python -m app.operators create reviewer --role viewer
docker compose --env-file .env.live -p relayguard-live exec proxy-api python -m app.operators rotate alice
docker compose --env-file .env.live -p relayguard-live exec proxy-api python -m app.operators disable reviewer
```

Rotation generates a new token and QR. Rotation and disablement invalidate existing sessions. Use the trusted console for lost authenticators. The viewer role cannot change keys or read logged prompt text. Any separately provided virtual key remains a spending credential. In the dashboard, rotation replaces a virtual key without resetting spend. Revocation stops future admission. Requests already dispatched may finish and incur charges. In an emergency, stop the proxy and revoke upstream credentials at the provider if the control plane is unavailable.

### Rates and limits

Edit `rates.json` at the project root. Its keys are the exact public model identifiers. Copy the profile structure from [the expired example](backend/rates.example.json). Remove unused entries. A profile needs a unique reviewed version without an EXAMPLE prefix, a future timezone-aware `valid_until`, provider (`openai`, `gemini` or `anthropic`), and verified upper bounds for `max_input` and `max_output`. Rates are USD per million tokens with up to three decimal places. Set all four fields, using normal rates where no discount applies. The cached and reasoning components are subsets of input and output. Where pricing changes above an input threshold, provide both `long_after` and a complete `long` rates object. Do not enable models with unsupported charges or usage formats.

Review each provider's billing terms and current prices before activation. Example and mock numbers are fixtures. No background price updates occur. Recreate the API after changes and confirm the dashboard model list. Expired rates block new dispatch. Inspect the rate version in request attempts. Default reservations cover the entire configured input ceiling plus the requested output maximum at conservative prices. Large context windows can make a small budget or TPM limit unusable. Never lower a ceiling below what the provider can actually bill just to accept requests.

Leave `counted_text=false` for strict operation. Enabling it sends eligible plain text to a provider count endpoint before final budget admission. It uses an initial rate and minimum budget check, a byte floor and a safety allowance. Endpoint failure falls back to the full ceiling. Count APIs may use different framing from chat and can underestimate billable tokens. See [OpenAI input counts](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count), [Gemini token counting](https://ai.google.dev/gemini-api/docs/tokens) and [Anthropic token counting](https://platform.claude.com/docs/en/build-with-claude/token-counting). An overrun can already have incurred charges when detected. Cost or total token overrun quarantines the key. Investigate before replacing it.

### Optional client HTTPS

Place a valid certificate chain and private key in `deploy/certs/fullchain.pem` and `deploy/certs/privkey.pem`. Restrict the directory and files to authorized readers, including the unprivileged Nginx container user. Verify the certificate hostname. Set `TLS_BIND` to the intended private interface in `.env.live` and limit access with the host firewall. Default HTTPS is loopback port 8443.

```sh
docker compose --env-file .env.live -p relayguard-live -f docker-compose.yml -f deploy/https.yml up -d --build --wait
```

Use the same file pair for subsequent lifecycle actions. Renew certificates and reload the listener before expiry. Check that unauthenticated GET /v1/models returns 401 and GET /admin/keys returns 404 over HTTPS. Never disable certificate verification. The overlay leaves local HTTP available. The edge limits requests, login attempts, body size and concurrent connections by source address. An additional reverse proxy can combine clients under one address. Apply independent limits there. Internal database connections use a private Docker network without transport encryption.

## Data handling

- Leave prompt logging disabled unless users consent. Enabling it stores up to 4,096 characters of serialized messages encrypted in request logs. Disabling it hides old prompts but does not erase them immediately. Request logs expire after `LOG_RETENTION_DAYS` (30 by default), checked hourly by the worker. Operator audit history, key records and tombstones persist. Maintain an explicit archival and deletion policy for those records and backups.
- Response caching is off in live mode by default. An Idempotency-Key can independently retain an encrypted reply for 24 hours, controlled by `IDEMPOTENCY_TTL` (3,600 to 604,800 seconds). Send `Cache-Control: no-store` to avoid storing a new reply. A fingerprint and request ID remain. Use a fresh high-entropy identifier per logical call. Never share one virtual key among users who must be isolated from each other.
- Volumes still contain metadata, digests, usage and timestamps. Enable host volume encryption and encrypted backups. The application key protects selected fields only. Protect core dumps and access logs as secrets. Never share rendered Compose configuration, environment files, enrollment screens or support bundles without review.
- For DATA_KEY compromise, isolate the instance and rotate upstream credentials. Migrate to fresh storage and a new key after reconciling usage. There is no in-place encrypted-data rekey tool. Changing the secret alone prevents access to existing data.

## Monitoring and recovery

Use `/healthz` inside the API container for Redis connectivity and queue capacity. Monitor the dashboard's backlog, delayed telemetry, unavailable keys, price expiry, disk space, Redis persistence health, request errors, clock drift and provider balances. Health alone does not prove PostgreSQL availability or valid prices. Reserve disk space for SQLite, WAL, replay entries and Redis AOF rewrites. Configure disk alerts and host resource limits. At the backlog threshold (`MAX_BACKLOG`, default 100,000) the proxy rejects new work with 503. In-flight events can exceed the threshold.

Keep [Redis append-only persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/) with fsync always and no eviction. Never flush the ledger or rebuild it from delayed logs. For consistent backups, stop ingress, drain traffic and telemetry, stop the stack cleanly and snapshot **all three volumes** (`pgdata`, `ledger`, `journal`) together with the matching configuration. Keep the encryption key separately. Test recovery on an isolated host without upstream access.

When a store fails, pause ingress. Preserve the original volumes for investigation. Recover the latest consistent set offline. An unexplained unavailable key, a restored snapshot or a missing store requires manual reconciliation of charges, outstanding holds, revocations and account changes against independent records. A matching older snapshot of all stores can revive credentials and spending capacity. Invalidate prior sessions and credentials, re-enroll trusted operators, revoke stale keys and issue replacement keys with verified remaining budgets before reopening. If state cannot be verified, use a clean deployment and keep old credentials disabled. No automatic refund is safe for uncertain bills.
