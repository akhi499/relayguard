# HTTP contract

The client base URL ends in `/v1`. The control plane has its own loopback listener. Use `Authorization: Bearer <virtual-key>` on client requests. JSON POST bodies must fit 128 KiB. Use TLS for any remote access.

## Chat

`GET /v1/models` lists the intersection of configured models and the key allowlist. Availability, expiry of a pricing profile and spending capacity are checked again on dispatch.

`POST /v1/chat/completions` accepts one model, 1–128 messages and one output. For example

```json
{
  "model": "gpt-4o",
  "messages": [{"role": "user", "content": "Say hello in Spanish."}],
  "temperature": 0,
  "max_completion_tokens": 64,
  "stream": false
}
```

Supported roles include system, developer, user, assistant and tool. Content can be text or text parts. Function tools, tool calls, sampling options, stop, seed, user and response format are subject to upstream support. Use one of `max_tokens` or `max_completion_tokens`. Default output limit is 512 and the gateway maximum is 65,536 subject to the model profile. See the [Chat schema](../backend/app/router.py) for exact fields. Unknown top-level fields are rejected. No images, audio, embeddings, Responses API, arbitrary upstream destinations or server-side tool execution are exposed.

For `stream: true`, read SSE `data:` events through `[DONE]`. A successful stream may include a usage-only event with empty choices. An error event after HTTP 200 is a failed stream. Treat a disconnect without a terminal marker as uncertain. Do not automatically resubmit interrupted streams. The proxy tries authorized alternatives on a provider 429, server error or timeout before content, subject to separate holds. The first content or tool delta ends fallback eligibility. Default TTFT timeout is 10 seconds. The shared circuit opens after three failures within the cooldown interval and resets after 30 seconds. Configure `TTFT_TIMEOUT`, `CIRCUIT_FAILURES` and `CIRCUIT_COOLDOWN`.

## Retries and caching

- Send an unpredictable `Idempotency-Key` of 1–128 ASCII letters, digits, periods, underscores, colons or hyphens. Reuse it only to retry the identical logical request on the same key. A changed normalized body or policy version returns 409. Concurrent, failed, streaming, large or non-stored duplicates also return 409. A successful stored JSON response up to 256 KiB can be replayed with its original request ID and no additional provider dispatch. The default lifetime is 24 hours. After expiry the same key can generate another charge. Disable automatic SDK retries or control the retry identity explicitly.
- If `CACHE_TTL` is positive, non-streaming requests with temperature zero or an explicit Cache-Control header may use the encrypted Redis response cache. The key includes virtual key ID, policy version and a hash of the normalized request. `no-cache` bypasses this cache. `no-store` also suppresses new replay bodies. It does not erase an earlier stored result. Cache hits still require valid admission and RPM capacity. Only primary responses with valid usage are cached.
- Inspect `X-Request-Id`, `X-Proxy-Cache` (HIT, MISS or BYPASS), `X-Proxy-Replay: true`, `X-Proxy-Fallback: true` and `X-Proxy-Accounting: reserved` where present. Final streaming accounting is available in the inspector because response headers precede usage.

| Status | Meaning |
| --- | --- |
| 400 / 413 | Invalid or oversized request |
| 401 / 403 | Invalid credential, expired key or forbidden model |
| 409 | Retry conflict, request already submitted or conflicting policy change |
| 424 | Provider rejected the request |
| 429 | Spending, request, token, concurrency, edge or provider limit |
| 502 / 503 / 504 | Upstream failure, service unavailable or timeout |

Application errors use an OpenAI-style `error` object with a machine-readable `code`, for example `budget_exceeded`. Transport and Nginx failures may have different bodies.

## Private control plane

Use `POST /admin/session` with the personal token as bearer and JSON `{"otp":"123456"}` to get a session. Use the returned `session` as bearer thereafter. The mock token accepts an empty code. Sign out with `DELETE /admin/session`.

| Route | Purpose |
| --- | --- |
| GET /admin/keys | Key policies, availability, current spend, models, role and queue health |
| POST /admin/keys | Issue a new key and return its secret once |
| PUT /admin/keys/{id} | Replace the policy |
| POST /admin/keys/{id}/rotate | Replace the secret while retaining counters |
| DELETE /admin/keys/{id} | Revoke access |
| GET /admin/logs | Latest 100 matching events. Filter by key UUID or category all, blocked, cache, fallback, errors |
| GET /admin/metrics | Aggregate usage for days equal to 1, 7 or 30 |
| GET /admin/audit | Last 100 audit entries |

Viewer sessions have read-only access to management operations. Admins can issue or edit a key with a policy like this one

```json
{
  "name": "Research agent",
  "allowed_models": ["gpt-4o", "gemini-2.5-flash"],
  "fallback_chain": ["gemini-2.5-flash"],
  "max_budget_usd": 5,
  "budget_window": "daily",
  "rpm_limit": 30,
  "tpm_limit": 2000000,
  "concurrency_limit": 4,
  "expires_at": null
}
```

Use a future timestamp with an explicit timezone for expiring access. Budget windows are daily or monthly in UTC, or lifetime. RPM and TPM use replenishing token buckets. Use one short-lived key per application and per trust boundary.
