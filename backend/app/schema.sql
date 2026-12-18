CREATE TABLE IF NOT EXISTS virtual_keys (
 id uuid PRIMARY KEY, key_hash text UNIQUE NOT NULL, key_prefix text NOT NULL,
 name text NOT NULL, max_budget_usd numeric(16,9) NOT NULL,
 current_spend_usd numeric(20,9) NOT NULL DEFAULT 0,
 budget_window text NOT NULL, rpm_limit int NOT NULL, tpm_limit int NOT NULL,
 allowed_models text[] NOT NULL, fallback_model text, fallback_chain text[] NOT NULL,
 is_active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS request_logs (
 id bigserial PRIMARY KEY, virtual_key_id uuid NOT NULL REFERENCES virtual_keys,
 request_id uuid NOT NULL UNIQUE, provider text, requested_model text NOT NULL, served_model text,
 prompt_tokens int NOT NULL, completion_tokens int NOT NULL, cost_usd numeric(20,9) NOT NULL,
 savings_usd numeric(20,9) NOT NULL DEFAULT 0, ttft_ms int, total_latency_ms int NOT NULL,
 status_code int NOT NULL, cache_hit boolean NOT NULL, fallback_used boolean NOT NULL,
 error_reason text, prompt text, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS key_recent ON request_logs(virtual_key_id, created_at DESC);
CREATE INDEX IF NOT EXISTS recent ON request_logs(created_at DESC);
CREATE TABLE IF NOT EXISTS model_pricing (
 model_name text PRIMARY KEY, provider text NOT NULL,
 input_cost_per_1m_tokens numeric(9,3) NOT NULL, output_cost_per_1m_tokens numeric(9,3) NOT NULL,
 max_input_tokens int NOT NULL, max_output_tokens int NOT NULL
);
CREATE TABLE IF NOT EXISTS seed_versions (name text PRIMARY KEY);

ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS expires_at timestamptz;
ALTER TABLE virtual_keys ADD COLUMN IF NOT EXISTS concurrency_limit int NOT NULL DEFAULT 64;
ALTER TABLE request_logs ADD COLUMN IF NOT EXISTS cached_tokens int DEFAULT 0;
ALTER TABLE request_logs ADD COLUMN IF NOT EXISTS reasoning_tokens int DEFAULT 0;
ALTER TABLE request_logs ADD COLUMN IF NOT EXISTS price_version text;
ALTER TABLE request_logs ADD COLUMN IF NOT EXISTS attempts jsonb;
CREATE TABLE IF NOT EXISTS audit_log(
 id bigserial PRIMARY KEY, actor text NOT NULL, action text NOT NULL,
 subject text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS audit_recent ON audit_log(created_at DESC);
CREATE TABLE IF NOT EXISTS operators(
 name text PRIMARY KEY, token_hash text UNIQUE NOT NULL, role text NOT NULL CHECK(role IN ('admin','viewer')),
 otp_secret text NOT NULL, last_step bigint NOT NULL DEFAULT 0, enabled boolean NOT NULL DEFAULT true);
CREATE TABLE IF NOT EXISTS sessions(
 digest text PRIMARY KEY, operator text REFERENCES operators ON DELETE CASCADE,
 expires timestamptz NOT NULL);
