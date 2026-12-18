import {
  lazy,
  Suspense,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  ArrowUpRight,
  ArrowRight,
  Clock3,
  DatabaseZap,
  Gauge,
  Layers,
  DollarSign,
  X,
  ChevronRight,
} from "lucide-react";
import {
  colors,
  usePoll,
  money,
  percent,
  qty,
  type Log,
  type Metrics,
} from "./api";
const Charts = lazy(() => import("./Charts"));
const time = (v: string) => new Date(v).toLocaleTimeString("en-GB");
export function Dialog({
  title,
  children,
  close,
  side = false,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
  side?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current!;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog ref={ref} className={side ? "side" : ""} onCancel={close}>
      <header>
        <h2>{title}</h2>
        <button aria-label="Close" onClick={close}>
          <X />
        </button>
      </header>
      {children}
    </dialog>
  );
}
export function Overview({ more }: { more: () => void }) {
  const [days, range] = useState(7);
  const { data: m, error } = usePoll<Metrics>("/admin/metrics?days=" + days);
  if (error) return <p role="alert">Metrics unavailable</p>;
  if (!m) return <p>Loading metrics…</p>;
  const cards = [
    {
      label: "Total spend",
      icon: DollarSign,
      value: money(m.spend),
      detail: "Across " + m.models.length + " models",
    },
    {
      label: "Total requests",
      icon: Layers,
      value: qty(m.requests),
      detail: qty(m.blocked) + " rate or budget limits",
    },
    {
      label: "Cache savings",
      icon: DatabaseZap,
      value: money(m.savings),
      detail:
        percent(m.hits, m.requests) +
        "% hits · " +
        percent(Number(m.savings), Number(m.spend) + Number(m.savings)) +
        "% saved",
    },
    {
      label: "p50 latency",
      icon: Gauge,
      value: qty(Math.round(m.p50)) + " ms",
      detail: "p95 · " + qty(Math.round(m.p95)) + " ms",
    },
  ];
  return (
    <>
      <header className="title">
        <div>
          <h1>Overview</h1>
          <p>Spend, traffic and performance across your gateway.</p>
        </div>
        <div className="seg">
          {[1, 7, 30].map((d) => (
            <button
              key={d}
              className={days === d ? "chosen" : ""}
              onClick={() => range(d)}
            >
              {d === 1 ? "24 hours" : d + " days"}
            </button>
          ))}
        </div>
      </header>
      <div className="cards">
        {cards.map(({ label, icon: Icon, value, detail }, i) => (
          <article className="box" key={label}>
            <header>
              {label}
              <Icon style={{ color: colors[i] }} />
            </header>
            <strong>{value}</strong>
            <small>{detail}</small>
          </article>
        ))}
      </div>
      <Suspense fallback={<p>Loading charts…</p>}>
        <Charts m={m} days={days} />
      </Suspense>
      <Logs more={more} />
    </>
  );
}
function Logs({ more }: { more?: () => void }) {
  const [filter, set] = useState("all"),
    [active, inspect] = useState<Log>();
  const { data, error } = usePoll<Log[]>("/admin/logs?category=" + filter);
  return (
    <article className="box logs">
      <header>
        <h2>
          {more ? "Recent requests" : "Live requests"}
          <i className="dot" />
        </h2>
        {more ? (
          <button className="link" onClick={more}>
            View all
            <ArrowUpRight />
          </button>
        ) : (
          <select
            aria-label="Filter requests"
            value={filter}
            onChange={(e) => set(e.target.value)}
          >
            {["all", "blocked", "cache", "fallback", "errors"].map((f) => (
              <option key={f} value={f}>
                {f === "all" ? "All requests" : f[0].toUpperCase() + f.slice(1)}
              </option>
            ))}
          </select>
        )}
      </header>
      {error && <div role="alert">Unable to refresh requests</div>}
      <div className="scroll">
        <table>
          <thead>
            <tr>
              {[
                "Time",
                "Virtual key",
                "Model",
                "Tokens",
                "Cost",
                "TTFT",
                "Latency",
                "Status",
                "",
              ].map((l) => (
                <th key={l}>{l}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data?.slice(0, more ? 6 : 100).map((row) => (
              <tr key={row.request_id} onClick={() => inspect(row)}>
                <td title={new Date(row.created_at).toLocaleString()}>
                  {time(row.created_at)}
                </td>
                <td>{row.name}</td>
                <td className="mono">
                  {row.served_model || row.requested_model}
                </td>
                <td>{qty(row.prompt_tokens + row.completion_tokens)}</td>
                <td>{money(row.cost_usd, 6)}</td>
                <td>{row.ttft_ms === null ? "—" : row.ttft_ms + " ms"}</td>
                <td>{row.total_latency_ms} ms</td>
                <td>
                  <span
                    className={
                      "badge " +
                      (row.status_code >= 400
                        ? "bad"
                        : row.cache_hit
                          ? "purple"
                          : row.fallback_used
                            ? "amber"
                            : "")
                    }
                  >
                    {row.status_code >= 400
                      ? row.status_code +
                        " " +
                        (row.error_reason || "error").replaceAll("_", " ")
                      : row.error_reason
                        ? "Reserved"
                        : row.cache_hit
                          ? "Cache hit"
                          : row.fallback_used
                            ? "Fallback"
                            : "Success"}
                  </span>
                </td>
                <td>
                  <button title="Inspect request" aria-label="Inspect request">
                    <ChevronRight />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!data?.length && (
        <p className="empty">
          {data ? "No matching requests yet." : "Loading requests…"}
        </p>
      )}
      {active && (
        <Dialog side title="Request details" close={() => inspect(undefined)}>
          <p>{new Date(active.created_at).toLocaleString()}</p>
          {[
            "reserved_unverified_usage",
            "usage_unavailable",
            "stream_interrupted",
            "client_disconnected",
          ].includes(active.error_reason ?? "") && (
            <p role="alert">
              Provider usage was incomplete. The gateway keeps the reservation
              for unverified attempts. Token counts may be estimates.
            </p>
          )}
          <h3>
            {active.requested_model}{" "}
            {active.fallback_used && (
              <>
                <ArrowRight /> {active.served_model}
              </>
            )}
          </h3>
          <div className="timing">
            <Clock3 />{" "}
            {active.ttft_ms === null
              ? "TTFT unavailable"
              : active.ttft_ms +
                " ms to first token · " +
                Math.max(0, active.total_latency_ms - active.ttft_ms) +
                " ms remaining"}{" "}
          </div>
          <dl>
            {Object.entries(active).map(([key, value]) => (
              <div key={key}>
                <dt>{key.replaceAll("_", " ")}</dt>
                <dd>
                  {key === "prompt" && !value
                    ? "Not logged"
                    : key === "attempts" && Array.isArray(value)
                      ? value
                          .map(
                            (x) =>
                              x.model +
                              " (" +
                              x.accounting +
                              ", " +
                              money(x.cost_nano / 1e9, 7) +
                              ")",
                          )
                          .join(" / ")
                      : String(value ?? "—")}
                </dd>
              </div>
            ))}
          </dl>
        </Dialog>
      )}
    </article>
  );
}
export function Requests() {
  return (
    <>
      <header className="title">
        <div>
          <h1>Requests</h1>
          <p>
            Inspect the last 100 matching requests. Refreshes every three
            seconds.
          </p>
        </div>
      </header>
      <Logs />
    </>
  );
}
