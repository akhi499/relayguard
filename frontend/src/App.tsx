import { useState, useEffect, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  Activity,
  ListChecks,
  BookOpen,
  ArrowRight,
  Check,
  Copy,
  KeyRound,
  LayoutDashboard,
  LogOut,
  RadioTower,
  SquareTerminal,
  ShieldCheck,
  Server,
  TriangleAlert,
} from "lucide-react";
import "@fontsource-variable/inter";
import "./style.css";
import { call, query, session, usePoll, type Config } from "./api";
import { Overview, Requests } from "./Overview";
import Reference from "./Reference";
import { Keys, Playground } from "./Controls";

const pages = [
  "Overview",
  "Virtual keys",
  "Requests",
  "Playground",
  "Audit",
  "API",
];
const icons = [
  LayoutDashboard,
  KeyRound,
  Activity,
  SquareTerminal,
  ListChecks,
  BookOpen,
];
const brand = (
  <div className="brand">
    <img width={32} src="/brand.svg" alt="" />
    Relayguard
  </div>
);
function Login({ enter }: { enter: () => void }) {
  const [message, set] = useState(""),
    [busy, wait] = useState(false),
    [copied, copy] = useState(false);
  const command = "docker compose exec proxy-api cat /tmp/admin-token";
  async function login(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const token = String(new FormData(e.currentTarget).get("token")).trim();
    wait(true);
    try {
      const { session: access } = await call<{ session: string }>(
        "/admin/session",
        "POST",
        { otp: String(new FormData(e.currentTarget).get("otp")).trim() },
        token,
      );
      const config = await call<Config>(
        "/admin/keys",
        "GET",
        undefined,
        access,
      );
      session(access);
      query.setQueryData(["/admin/keys"], config);
      enter();
    } catch (err) {
      set((err as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <main className="gate">
      <div className="login">
        {brand}
        <form onSubmit={login} className="box">
          <div className="chipIcon">
            <ShieldCheck size={24} />
          </div>
          <h1>Open control plane</h1>
          <p>Manage access, spending limits and model traffic.</p>
          <label>
            Admin token
            <input
              name="token"
              type="password"
              autoComplete="off"
              required
              placeholder="Enter your admin token"
            />
          </label>
          <label>
            Authenticator code <small>Leave blank for the local demo</small>
            <input
              autoComplete="one-time-code"
              name="otp"
              inputMode="numeric"
              pattern="[0-9]{6}"
              placeholder="6 digits"
              maxLength={6}
            />
          </label>
          {message && <div role="alert">{message}</div>}
          <button className="primary" disabled={busy}>
            {busy ? "Connecting…" : "Sign in"}
            <ArrowRight />
          </button>
          <section>
            <b>Running the local demo?</b>
            <p>Run this command in your project folder to get the token.</p>
            <button
              type="button"
              className="copy"
              title="Copy command"
              onClick={async () => {
                await navigator.clipboard.writeText(command);
                copy(true);
              }}
            >
              <code>{command}</code>
              {copied ? <Check /> : <Copy />}
            </button>
          </section>
        </form>
        <small>Credentials stay in memory until you sign out or reload.</small>
      </div>
    </main>
  );
}

function Console({ exit }: { exit: () => void }) {
  const [page, go] = useState(0);
  const { data: c, error } = usePoll<Config>("/admin/keys");
  return (
    <div className="shell">
      <aside>
        {brand}
        <div className="eyebrow">Workspace</div>
        <nav>
          {pages.map((p, i) => {
            const Icon = icons[i];
            return (
              <button
                className={page === i ? "selected" : ""}
                onClick={() => go(i)}
                key={p}
              >
                <Icon />
                {p}
              </button>
            );
          })}
        </nav>
        <footer>
          <div className="identity">
            <span>{c?.actor.slice(0, 2).toUpperCase()}</span>
            <div>
              {c?.actor}
              <small>{c?.role} access</small>
            </div>
            <button
              title="Sign out"
              aria-label="Sign out"
              onClick={() => {
                void call("/admin/session", "DELETE").catch(() => {});
                exit();
              }}
            >
              <LogOut />
            </button>
          </div>
        </footer>
      </aside>
      <main className="console">
        <div className="topline">
          <span>
            <Server />
            Gateway <i>/</i> <strong>{pages[page]}</strong>
          </span>
          <span>
            <span className="mode">
              <RadioTower />
              {c?.mock ? "Mock upstream" : "Live upstream"}
            </span>
            <span className="status">
              <i className={error ? "dot red" : "dot"} />
              {error ? "Disconnected" : "Connected"}
            </span>
          </span>
        </div>
        <div className="workspace">
          {error && (
            <div role="alert">
              Refresh failed. Check your connection and sign in again if the
              token changed.
            </div>
          )}
          {c?.logging && (
            <div role="alert">
              <TriangleAlert /> Prompt logging enabled
            </div>
          )}
          {c?.delayed && (
            <div role="alert">
              Log delivery delayed. {c.backlog} events pending on disk.
            </div>
          )}
          {!!c?.dropped && (
            <div role="alert">
              {c.dropped} events dropped while telemetry was unavailable
            </div>
          )}
          {c &&
            [
              <Overview more={() => go(2)} />,
              <Keys config={c} />,
              <Requests />,
              <Playground config={c} />,
              <Audit />,
              <Reference mock={c.mock} model={c.models[0].name} />,
            ][page]}
        </div>
      </main>
    </div>
  );
}
function Audit() {
  const { data, error } = usePoll<
    {
      id: number;
      actor: string;
      action: string;
      subject: string;
      created_at: string;
    }[]
  >("/admin/audit");
  return (
    <>
      <header className="title">
        <div>
          <h1>Access history</h1>
          <p>The last 100 account and virtual key changes.</p>
        </div>
      </header>
      <article className="box scroll">
        {error && <p role="alert">Audit unavailable</p>}
        <table>
          <thead>
            <tr>
              {["Time", "Operator", "Action", "Subject"].map((t) => (
                <th key={t}>{t}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data?.map((a) => (
              <tr key={a.id}>
                <td>{new Date(a.created_at).toLocaleString()}</td>
                <td>{a.actor}</td>
                <td>{a.action.replaceAll("_", " ")}</td>
                <td className="mono">{a.subject}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {data?.length === 0 && (
          <p className="empty">No changes recorded yet.</p>
        )}
      </article>
    </>
  );
}
function App() {
  const [inside, set] = useState(false);
  useEffect(() => {
    const clear = () => {
      session("");
      set(false);
    };
    window.addEventListener("session-ended", clear);
    return () => window.removeEventListener("session-ended", clear);
  }, []);
  return inside ? (
    <Console
      exit={() => {
        session("");
        set(false);
      }}
    />
  ) : (
    <Login enter={() => set(true)} />
  );
}
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={query}>
    <App />
  </QueryClientProvider>,
);
