import { QueryClient, useQuery } from "@tanstack/react-query";

export type Policy = {
  name: string;
  max_budget_usd: number;
  budget_window: string;
  allowed_models: string[];
  fallback_chain: string[];
  rpm_limit: number;
  concurrency_limit: number;
  expires_at: string | null;
  tpm_limit: number;
};
export type Key = Policy & {
  id: string;
  key_prefix: string;
  current_spend_usd: number;
  is_active: boolean;
  available: boolean;
};
export type Model = {
  name: string;
  provider: string;
  mi: number;
  ip: number;
  op: number;
};
export type Config = {
  mock: boolean;
  actor: string;
  role: "admin" | "viewer";
  backlog: number;
  delayed: boolean;
  logging: boolean;
  cache_ttl: number;
  dropped: number;
  models: Model[];
  keys: Key[];
};
export type Log = {
  request_id: string;
  name: string;
  requested_model: string;
  served_model: string;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  ttft_ms: number | null;
  total_latency_ms: number;
  error_reason: string | null;
  status_code: number;
  created_at: string;
  cache_hit: boolean;
  fallback_used: boolean;
  provider: string;
  prompt?: string;
};
export type Metrics = {
  requests: number;
  spend: number;
  savings: number;
  hits: number;
  p50: number;
  p95: number;
  blocked: number;
  series: { t: string; spend: number; tokens: number }[];
  models: { model: string; spend: number; requests: number }[];
};
export const query = new QueryClient({
  defaultOptions: { queries: { retry: false, refetchInterval: 3000 } },
});
let token = "";
export function session(value: string) {
  token = value;
  query.clear();
}
export async function call<T>(
  url: string,
  method = "GET",
  data?: unknown,
  key = token,
  headers: Record<string, string> = {},
): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: {
      Authorization: "Bearer " + key,
      "Content-Type": "application/json",
      ...headers,
    },
    body: JSON.stringify(data),
    cache: "no-store",
    redirect: "error",
  });
  const json = await res.json().catch(() => null);
  if (res.status === 401 && token && url.startsWith("/admin/") && key === token)
    window.dispatchEvent(new Event("session-ended"));
  if (!res.ok) throw Error(json?.error?.message || "Gateway unavailable");
  return json;
}
export function usePoll<T>(url: string) {
  return useQuery<T>({ queryKey: [url], queryFn: () => call<T>(url) });
}
export const refresh = () => query.invalidateQueries();
export const money = (n: number, digits = 2) =>
  "$" +
  Number(n).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
export const qty = (n: number) => Number(n).toLocaleString("en-US");
export const percent = (n: number, total: number) =>
  total ? Math.round((100 * n) / total) : 0;
export const colors = ["#ad91ff", "#50d4bc", "#6eabff", "#f5b76a", "#f08cac"];
