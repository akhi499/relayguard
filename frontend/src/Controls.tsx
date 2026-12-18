import { useState, type FormEvent } from "react";
import {
  Check,
  Copy,
  Pencil,
  Plus,
  Power,
  Send,
  Zap,
  KeyRound,
} from "lucide-react";
import {
  call,
  money,
  qty,
  refresh,
  percent,
  type Policy,
  type Config,
  type Key,
} from "./api";
import { Dialog } from "./Overview";
const endpoint = "/admin/keys";
function Editor({
  config,
  item,
  close,
}: {
  config: Config;
  item?: Key;
  close: () => void;
}) {
  const [allowed, allow] = useState(
      item?.allowed_models ?? config.models.map((m) => m.name),
    ),
    [chain, route] = useState(item?.fallback_chain ?? []),
    [busy, wait] = useState(false),
    [raw, show] = useState(""),
    [err, set] = useState(""),
    [copied, copy] = useState(false);
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const p: Policy = {
      name: String(f.get("name")).trim(),
      max_budget_usd: Number(f.get("cap")),
      budget_window: String(f.get("window")),
      rpm_limit: Number(f.get("rpm")),
      concurrency_limit: Number(f.get("parallel")),
      expires_at: f.get("expiry")
        ? new Date(String(f.get("expiry"))).toISOString()
        : null,
      tpm_limit: Number(f.get("tpm")),
      allowed_models: allowed,
      fallback_chain: chain,
    };
    wait(true);
    try {
      if (item) {
        await call(endpoint + "/" + item.id, "PUT", p);
        close();
      } else show((await call<{ key: string }>(endpoint, "POST", p)).key);
      refresh();
    } catch (err) {
      set((err as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <Dialog
      title={
        raw
          ? "Virtual key created"
          : item
            ? "Edit guardrails"
            : "New virtual key"
      }
      close={() => {
        if (!busy) close();
      }}
    >
      {raw ? (
        <>
          <p>Save this secret now. You won’t see it again.</p>
          <code className="secret">{raw}</code>
          <button
            className="primary"
            onClick={async () => {
              await navigator.clipboard.writeText(raw);
              copy(true);
            }}
          >
            {copied ? <Check /> : <Copy />}
            {copied ? "Copied" : "Copy key"}
          </button>
          <button onClick={close}>Done</button>
        </>
      ) : (
        <form onSubmit={save}>
          <label>
            Key name
            <input
              name="name"
              required
              maxLength={64}
              defaultValue={item?.name}
              placeholder="e.g. Support assistant"
            />
          </label>
          <div className="pair">
            <label>
              Budget (USD)
              <input
                name="cap"
                type="number"
                min="0.000000001"
                step="any"
                max="100000"
                required
                defaultValue={item?.max_budget_usd ?? 5}
              />
            </label>
            <label>
              Reset window
              <select name="window" defaultValue={item?.budget_window}>
                {["daily", "monthly", "lifetime"].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
            <label>
              Requests / minute
              <input
                name="rpm"
                type="number"
                min={1}
                max={100000}
                required
                defaultValue={item?.rpm_limit ?? 60}
              />
            </label>
            <label>
              Tokens / minute
              <input
                name="tpm"
                type="number"
                min={1}
                max={100000000}
                required
                defaultValue={item?.tpm_limit ?? 2000000}
              />
            </label>
            <label>
              Concurrent requests
              <input
                name="parallel"
                required
                type="number"
                min={1}
                max={512}
                defaultValue={item?.concurrency_limit ?? 64}
              />
            </label>
          </div>
          <label>
            Expires at (local time, optional)
            <input
              name="expiry"
              type="datetime-local"
              defaultValue={
                item?.expires_at
                  ? new Date(
                      Date.parse(item.expires_at) -
                        new Date(item.expires_at).getTimezoneOffset() * 60000,
                    )
                      .toISOString()
                      .slice(0, 16)
                  : ""
              }
            />
          </label>
          <fieldset>
            <legend>Allowed models</legend>
            {config.models.map(({ name }) => (
              <label key={name}>
                <input
                  type="checkbox"
                  checked={allowed.includes(name)}
                  onChange={(e) => {
                    allow(
                      e.target.checked
                        ? [...allowed, name]
                        : allowed.filter((x) => x !== name),
                    );
                    route(chain.filter((x) => x !== name));
                  }}
                />
                {name}
              </label>
            ))}
          </fieldset>
          <label>
            Fallback order
            <select
              value=""
              onChange={(e) => route([...chain, e.target.value])}
              disabled={chain.length >= 4}
            >
              <option value="" disabled>
                Add a fallback model
              </option>
              {allowed
                .filter((x) => !chain.includes(x))
                .map((x) => (
                  <option key={x}>{x}</option>
                ))}
            </select>
          </label>
          <div className="pills">
            {chain.map((name, i) => (
              <button
                type="button"
                key={name}
                onClick={() => route(chain.filter((x) => x !== name))}
              >
                {i + 1}. {name} ×
              </button>
            ))}
          </div>
          {err && <div role="alert">{err}</div>}
          <button className="primary" disabled={!allowed.length || busy}>
            {busy ? "Saving…" : item ? "Save changes" : "Create key"}
          </button>
        </form>
      )}
    </Dialog>
  );
}
export function Keys({ config }: { config: Config }) {
  const [editor, edit] = useState<Key | null | undefined>(),
    [err, set] = useState("");
  const [rotating, rotate] = useState<Key>(),
    [replacement, reveal] = useState(""),
    [saving, save] = useState(false);
  async function replaceKey() {
    if (!rotating) return;
    save(true);
    try {
      const result = await call<{ key: string }>(
        endpoint + "/" + rotating.id + "/rotate",
        "POST",
      );
      reveal(result.key);
      refresh();
    } catch (e) {
      set((e as Error).message);
      rotate(undefined);
    } finally {
      save(false);
    }
  }
  async function revoke(id: string) {
    try {
      set("");
      await call(endpoint + "/" + id, "DELETE");
      await refresh();
    } catch (err) {
      set((err as Error).message);
    }
  }
  return (
    <>
      <header className="title">
        <div>
          <h1>Virtual keys</h1>
          <p>
            Set spending limits and routing per application. Revocation is
            permanent.
          </p>
        </div>
        {config.role === "admin" && (
          <button className="primary" onClick={() => edit(null)}>
            <Plus />
            New key
          </button>
        )}
        {rotating && (
          <Dialog
            title={replacement ? "Replacement key" : "Rotate key?"}
            close={() => {
              if (!saving) {
                rotate(undefined);
                reveal("");
              }
            }}
          >
            {replacement ? (
              <>
                <p>Save the replacement now. You cannot retrieve it again.</p>
                <code className="secret">{replacement}</code>
                <button
                  className="primary"
                  onClick={() => navigator.clipboard.writeText(replacement)}
                >
                  Copy key
                </button>
              </>
            ) : (
              <>
                <p>
                  The current secret for {rotating.name} will stop working
                  immediately. Spending, limits and expiration stay in place.
                </p>
                <button
                  className="primary"
                  disabled={saving}
                  onClick={replaceKey}
                >
                  Replace secret
                </button>
              </>
            )}
          </Dialog>
        )}
      </header>
      {err && <div role="alert">{err}</div>}
      <article className="box scroll">
        <table>
          <thead>
            <tr>
              {[
                "Key",
                "Status",
                "Spend / budget",
                "RPM · TPM",
                "Models / fallback",
                "Actions",
              ].map((h) => (
                <th key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {config.keys.map((k) => (
              <tr key={k.id}>
                <td>
                  <b>{k.name}</b>
                  <small className="mono">{k.key_prefix}…</small>
                </td>
                <td>
                  <span
                    className={
                      "badge " + (k.is_active && k.available ? "" : "bad")
                    }
                  >
                    {!k.is_active
                      ? "Revoked"
                      : k.expires_at && Date.parse(k.expires_at) <= Date.now()
                        ? "Expired"
                        : k.available
                          ? "Active"
                          : "Unavailable"}
                  </span>
                </td>
                <td>
                  {money(
                    k.current_spend_usd,
                    Number(k.current_spend_usd) < 0.01 ? 6 : 2,
                  )}{" "}
                  /{" "}
                  {money(
                    k.max_budget_usd,
                    Number(k.max_budget_usd) < 0.01 ? 6 : 2,
                  )}
                  <div className="progress">
                    <div
                      style={{
                        width:
                          Math.min(
                            100,
                            percent(k.current_spend_usd, k.max_budget_usd),
                          ) + "%",
                      }}
                    />
                  </div>
                  <small>{k.budget_window}</small>
                  {k.expires_at && (
                    <small>
                      Expires {new Date(k.expires_at).toLocaleString()}
                    </small>
                  )}
                </td>
                <td>
                  {qty(k.rpm_limit)} · {qty(k.tpm_limit)}
                </td>
                <td title={k.allowed_models.join(", ")}>
                  {k.allowed_models.length} allowed
                  <small>{k.fallback_chain.join(" → ") || "No fallback"}</small>
                </td>
                <td>
                  {config.role === "admin" && k.is_active && (
                    <div className="actions">
                      <button
                        aria-label={"Edit " + k.name}
                        onClick={() => edit(k)}
                      >
                        <Pencil />
                      </button>
                      <button onClick={() => rotate(k)}>Rotate</button>
                      <button className="danger" onClick={() => revoke(k.id)}>
                        <Power />
                        Revoke
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!config.keys.length && (
          <p className="empty">
            Create a virtual key to send your first request.
          </p>
        )}
      </article>
      {editor !== undefined && (
        <Editor
          config={config}
          item={editor ?? undefined}
          close={() => edit(undefined)}
        />
      )}
    </>
  );
}

export function Playground({ config: c }: { config: Config }) {
  const [result, show] = useState(""),
    [busy, wait] = useState(false),
    [steps, mark] = useState<string[]>([]),
    [key, store] = useState(""),
    [model, choose] = useState(
      c.models.find((m) => m.name === "gpt-4o")?.name ?? c.models[0].name,
    );

  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    wait(true);
    show("");
    try {
      const failure = String(f.get("failure") || "");
      const reply = await call<{
        choices: { message: { content: string } }[];
        model: string;
        usage?: { total_tokens: number };
      }>(
        "/v1/chat/completions",
        "POST",
        {
          model,
          temperature: 0,
          messages: [{ role: "user", content: f.get("prompt") }],
        },
        key.trim(),
        failure ? { "X-Mock-Failure": failure } : {},
      );
      show(
        reply.choices[0].message.content +
          "\n\n" +
          reply.model +
          " · " +
          (reply.usage?.total_tokens ?? "Unknown") +
          " tokens",
      );
    } catch (err) {
      show((err as Error).message);
    } finally {
      wait(false);
      refresh();
    }
  }
  async function loop() {
    wait(true);
    mark([]);
    show("");
    let id = "";
    try {
      const k = await call<{ id: string; key: string }>(endpoint, "POST", {
        name: "Loop simulation",
        max_budget_usd: 0.02,
        budget_window: "lifetime",
        allowed_models: ["gpt-4o"],
      });
      id = k.id;
      for (let i = 0; i < 20; i++) {
        try {
          await call(
            "/v1/chat/completions",
            "POST",
            {
              model: "gpt-4o",
              messages: [{ role: "user", content: "loop ".repeat(756) }],
            },
            k.key,
            { "X-Mock-Failure": "ok", "Cache-Control": "no-store" },
          );
          mark((a) => [...a, "Passed"]);
        } catch (err) {
          mark((a) => [...a, (err as Error).message]);
        }
        await new Promise((resolve) => setTimeout(resolve, 85));
      }
    } catch (err) {
      show((err as Error).message);
    } finally {
      if (id)
        await call(endpoint + "/" + id, "DELETE").catch(() =>
          show("Could not revoke the simulation key. Check Virtual keys."),
        );
      wait(false);
      refresh();
    }
  }
  return (
    <>
      <header className="title">
        <div>
          <h1>Playground</h1>
          <p>Test a virtual key against the gateway.</p>
        </div>
      </header>
      <div className="play">
        <form className="box" onSubmit={send}>
          <h2>
            <KeyRound /> Send a request
          </h2>
          <label>
            Virtual key
            <input
              type="password"
              value={key}
              required
              autoComplete="off"
              placeholder="sk-guard-…"
              onChange={(e) => store(e.target.value)}
            />
          </label>
          <label>
            Model
            <select value={model} onChange={(e) => choose(e.target.value)}>
              {c.models.map((x) => (
                <option key={x.name}>{x.name}</option>
              ))}
            </select>
          </label>
          {c.mock ? (
            <label>
              Simulate provider behavior
              <select name="failure">
                <option value="">Normal</option>
                <option value="429">Rate limit (429)</option>
                <option value="timeout">First token timeout</option>
              </select>
            </label>
          ) : (
            <p>
              Live billing is enabled. Each provider attempt reserves its own
              budget.
            </p>
          )}
          <label>
            Prompt
            <textarea
              name="prompt"
              required
              defaultValue="Explain token budgets in one sentence."
            />
          </label>
          <button disabled={busy} className="primary">
            <Send />
            Send prompt
          </button>
          {result && <pre>{result}</pre>}
        </form>
        <article className="box">
          <h2>
            <Zap />
            Runaway loop simulation
          </h2>
          <p>
            Send 20 rapid requests against a temporary key with a $0.02 lifetime
            budget. Each mock response costs $0.002.
          </p>
          <div className="steps">
            {Array.from({ length: 20 }, (_, i) => (
              <div
                key={i}
                title={steps[i]}
                className={
                  !steps[i] ? "" : steps[i] === "Passed" ? "good" : "bad"
                }
              >
                {i + 1}
              </div>
            ))}
          </div>
          <p aria-live="polite">
            {steps.filter((s) => s === "Passed").length} passed ·{" "}
            {steps.filter((s) => s === "Budget exceeded").length} blocked ·{" "}
            {
              steps.filter((s) => !["Passed", "Budget exceeded"].includes(s))
                .length
            }{" "}
            other errors
          </p>
          <button
            className="secondary"
            disabled={busy || !c.mock || c.role !== "admin"}
            onClick={loop}
          >
            <Zap />
            {c.mock ? "Run simulation" : "Only available in mock mode"}
          </button>
        </article>
      </div>
    </>
  );
}
