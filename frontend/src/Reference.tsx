import { useState } from "react";
import { Send } from "lucide-react";

export default function Reference({
  mock,
  model,
}: {
  mock: boolean;
  model: string;
}) {
  const [key, setKey] = useState(""),
    [path, select] = useState("/v1/models"),
    [idem, setIdem] = useState(""),
    [result, show] = useState(""),
    [sending, wait] = useState(false);
  const [payload, edit] = useState(
    JSON.stringify(
      {
        model,
        messages: [{ role: "user", content: "Hello!" }],
        max_completion_tokens: 64,
        temperature: 0,
      },
      null,
      2,
    ),
  );
  const chat = path !== "/v1/models";
  async function run() {
    wait(true);
    show("");
    try {
      const body = chat ? JSON.parse(payload) : undefined;
      if (chat && body.stream)
        throw Error("Use the streaming SDK example in the README for SSE.");
      const response = await fetch(path, {
        method: chat ? "POST" : "GET",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer " + key.trim(),
          ...(idem ? { "Idempotency-Key": idem } : {}),
        },
        body: chat ? JSON.stringify(body) : undefined,
        redirect: "error",
      });
      const meta = Array.from(response.headers.entries())
        .filter(
          ([name]) => name.startsWith("x-proxy-") || name === "x-request-id",
        )
        .map((x) => x.join(": "))
        .join("\n");
      show(
        "HTTP " +
          response.status +
          "\n" +
          meta +
          "\n\n" +
          JSON.stringify(await response.json(), null, 2),
      );
    } catch (e) {
      show((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <>
      <header className="title">
        <div>
          <h1>API reference</h1>
          <p>
            Run requests against this installation using a virtual key. The client
            port accepts only /v1 routes.
          </p>
        </div>
      </header>
      <div className="play">
        <article className="box">
          <h2>Request</h2>
          <label>
            Endpoint
            <select
              value={path}
              onChange={(e) => {
                select(e.target.value);
                show("");
              }}
            >
              <option value="/v1/models">GET /v1/models</option>
              <option value="/v1/chat/completions">
                POST /v1/chat/completions
              </option>
            </select>
          </label>
          <label>
            Virtual key
            <input
              type="password"
              autoComplete="off"
              value={key}
              placeholder="sk-guard-…"
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          {chat ? (
            <>
              <label>
                Idempotency-Key (optional)
                <input
                  maxLength={128}
                  value={idem}
                  onChange={(e) => setIdem(e.target.value)}
                />
              </label>
              <label>
                JSON body
                <textarea
                  className="mono"
                  rows={12}
                  value={payload}
                  onChange={(e) => edit(e.target.value)}
                />
              </label>
              <p>
                Supply one model and a list of messages. Text and function calls
                are supported. Reuse a retry key only for the same request.
                Streaming clients receive SSE with a final usage event when
                available.
              </p>
              {!mock && (
                <p role="alert">
                  Live billing is enabled. Sending this request may incur
                  charges.
                </p>
              )}
            </>
          ) : (
            <p>
              Returns the models available to this key. This request does not
              contact an upstream provider.
            </p>
          )}
          <button
            className="primary"
            style={{ marginTop: 20 }}
            disabled={!key.trim() || sending}
            onClick={run}
          >
            <Send />
            {sending ? "Sending…" : "Send request"}
          </button>
        </article>
        <article className="box">
          <h2>Response</h2>
          <pre aria-live="polite">
            {result ||
              "Send a request to inspect its status, headers and response body."}
          </pre>
          <h3>Response codes</h3>
          <dl>
            {[
              [200, "Accepted or replayed"],
              [400, "Invalid request"],
              [401, "Expired, revoked or unknown key"],
              [403, "Model outside the allowlist"],
              [409, "Retry conflict or already submitted"],
              [429, "Budget, rate or concurrency limit"],
              [503, "Ledger or provider unavailable"],
            ].map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
        </article>
      </div>
    </>
  );
}
