# Changelog

## 0.2.0-beta.1

- Added independently checkpointed Redis reservations, an encrypted SQLite outbox, encrypted retries, duplicate detection and stale-ledger rejection.
- Added reviewed rate cards, cached and reasoning token accounting, optional provider token counts and per-attempt records.
- Added named operators, TOTP, read-only access, session expiry, audit history, virtual key rotation, expiration and concurrency limits.
- Added the optional TLS listener, request limits, source packaging, an offline simulator, onboarding, SDK examples and CI release checks.

**Breaking change.** Use fresh volumes, re-enroll operators and reissue keys after reconciling spending. Never migrate an old Redis ledger alone. Read [SECURITY.md](SECURITY.md) before connecting providers.

## 0.1.0-beta

Initial local gateway and dashboard prototype.
