import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, type Detail, type Live, type Status, type Summary } from "./api";

const STATUS: Record<Status, { label: string; tone: "busy" | "act" | "good" | "bad" | "idle" }> = {
  investigating: { label: "Investigating", tone: "busy" },
  awaiting_approval: { label: "Needs approval", tone: "act" },
  applying: { label: "Applying fix", tone: "busy" },
  resolved: { label: "Resolved", tone: "good" },
  not_recovered: { label: "Not recovered", tone: "bad" },
  escalated: { label: "Escalated", tone: "act" },
  rejected: { label: "Rejected", tone: "idle" },
  outdated: { label: "Not run, outdated", tone: "idle" },
  no_fault: { label: "False alarm", tone: "good" },
  needs_review: { label: "Needs review", tone: "act" },
  failed: { label: "Failed", tone: "bad" },
};

const words = (s: string) => {
  const w = s.replaceAll("_", " ").replace(/\b(db|cpu)\b/g, (x) => x.toUpperCase());
  return w[0].toUpperCase() + w.slice(1);
};
const time = (s: number) => new Date(s * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** Calls load now and then again `ms` after each answer, so a slow API is never asked twice at once. */
function usePoll<T>(load: () => Promise<T>, ms: number): { data: T | null; error: string | null; refresh: () => void } {
  const [state, setState] = useState<{ data: T | null; error: string | null }>({ data: null, error: null });
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const data = await load();
        if (live) setState({ data, error: null });
      } catch (e) {
        if (live) setState((s) => ({ ...s, error: (e as Error).message }));
      }
      if (live) timer = setTimeout(tick, ms);
    };
    tick();
    return () => { live = false; clearTimeout(timer); };
  }, [load, ms, round]);
  return { ...state, refresh: useCallback(() => setRound((r) => r + 1), []) };
}

function Badge({ status }: { status: Status }) {
  return <span className={`badge ${STATUS[status].tone}`}>{STATUS[status].label}</span>;
}

function Services({ live, error }: { live: Live | null; error: string | null }) {
  if (!live) return <p className="muted">{error ? `Can't read the services: ${error}` : "Reading the services…"}</p>;
  return (
    <>
      {error && <p className="error">Showing the last reading. {error}</p>}
      <div className="services">
        {Object.entries(live.services).map(([name, s]) => {
          const m = s.metrics;
          const failing = (m.error_rate_5xx ?? 0) > 0.02;
          const alarms = new Set(s.signals.map((x) => x.fault));
          const cells: [string, string, boolean][] = [
            ["p95", m.latency_p95_ms == null ? "–" : `${m.latency_p95_ms} ms`, false],
            ["errors", m.error_rate_5xx == null ? "–" : `${(m.error_rate_5xx * 100).toFixed(1)}%`, failing],
            ["CPU cores", m.cpu_cores_used == null ? "–" : `${m.cpu_cores_used}`, alarms.has("cpu_saturation")],
            ["memory", m.memory_rss_mb == null ? "–" : `${m.memory_rss_mb} MB`, alarms.has("memory_leak")],
            ["DB pool", m.db_pool ? `${m.db_pool.in_use}/${m.db_pool.max}` : "–", alarms.has("db_connection_leak")],
          ];
          return (
            <section key={name} className={`service ${s.signals.length ? "alarm" : ""}`} aria-label={name}>
              <header>
                <h3>{name}</h3>
                <span className="muted">{s.health.version ?? s.health.status}</span>
              </header>
              <dl>
                {cells.map(([k, v, bad]) => (
                  <div key={k} className={bad ? "bad" : ""}><dt>{k}</dt><dd>{v}</dd></div>
                ))}
              </dl>
              <p className="verdict">{s.signals.map((x) => words(x.fault)).join(", ") || (failing ? "Failing, but the cause is not in this service" : "Within normal range")}</p>
            </section>
          );
        })}
      </div>
      {live.database.map((x) => <p key={x.fault} className="error">Postgres: {x.detail}</p>)}
    </>
  );
}

function Incident({ incident: i, token, onChange }: { incident: Detail; token: string; onChange: () => void }) {
  const [by, setBy] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  async function decide(approve: boolean) {
    setSending(true);
    setError(null);
    try {
      await api.decide(i.id, approve, by.trim(), token);
    } catch (e) {
      setError((e as Error).message);
    }
    setSending(false);
    onChange();
  }

  return (
    <article>
      <header className="title">
        <h2>{i.alert}</h2>
        <Badge status={i.status} />
      </header>
      <p className="muted">Opened {time(i.created_at)}, {i.agent === "llm" ? "LLM agent" : "rule-based agent"}, incident {i.id}</p>

      {i.diagnosis && (
        <section>
          <h3>Root cause</h3>
          <p className="cause">
            {i.diagnosis.fault_type === "none" ? "No fault found" : `${words(i.diagnosis.fault_type)} in ${i.diagnosis.root_cause_service}`}
          </p>
          <p>{i.diagnosis.summary}</p>
        </section>
      )}
      {i.outcome && <section><h3>Outcome</h3><p>{i.outcome}{i.decided_by && ` (decided by ${i.decided_by})`}</p></section>}

      {i.status === "awaiting_approval" && i.proposal && (
        <section className="decision">
          <h3>Proposed fix: {i.proposal.action} {i.proposal.service}</h3>
          <p>{i.proposal.reason}</p>
          <div className="row">
            <label>Your name<input value={by} onChange={(e) => setBy(e.target.value)} /></label>
            <button className="primary" disabled={!by.trim() || !token || sending} onClick={() => decide(true)}>
              Approve {i.proposal.action}
            </button>
            <button disabled={!by.trim() || !token || sending} onClick={() => decide(false)}>Reject</button>
          </div>
          {!token && <p className="muted">Enter the approver token at the top of the page to decide.</p>}
          {error && <p className="error" role="alert">{error}</p>}
        </section>
      )}

      {i.evidence_checks.length > 0 && (
        <section>
          <h3>Does the telemetry agree?</h3>
          <ul className="checks">
            {i.evidence_checks.map((c, n) => (
              <li key={n}>
                <strong className={c.supported ? "good" : "bad"}>{c.supported ? "Yes" : "No"}</strong>
                <span>{c.claim}<small>{c.signals.map((s) => `${s.service}: ${s.detail}`).join("; ") || "every reading is within normal range"}</small></span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {i.steps.length > 0 && (
        <section>
          <h3>What the agent did</h3>
          <ol className="steps">
            {i.steps.map((s) => (
              <li key={s.n}>
                <details>
                  <summary><span className="muted">{s.t.toFixed(1)} s</span>{words(s.tool)} {typeof s.args.service === "string" && s.args.service}</summary>
                  <pre>{JSON.stringify(s.result, null, 2)}</pre>
                </details>
              </li>
            ))}
          </ol>
        </section>
      )}
    </article>
  );
}

export function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem("approver-token") ?? "");
  const [picked, setPicked] = useState<string | null>(null);
  const [alert, setAlert] = useState("");
  const [agent, setAgent] = useState("baseline");
  const [error, setError] = useState<string | null>(null);
  const live = usePoll(api.live, 5000);
  const list = usePoll<Summary[]>(api.incidents, 2000);
  const id = picked ?? list.data?.[0]?.id ?? null;
  const detail = usePoll<Detail | null>(useCallback(() => (id ? api.incident(id) : Promise.resolve(null)), [id]), 2000);
  const field = useRef<HTMLInputElement>(null);

  useEffect(() => sessionStorage.setItem("approver-token", token), [token]);

  async function open(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      setPicked((await api.open(alert.trim(), agent, token)).id);
      setAlert("");
      list.refresh();
    } catch (err) {
      setError((err as Error).message);
      field.current?.focus();
    }
  }

  return (
    <main>
      <header className="top">
        <h1>AI SRE agent</h1>
        <label>Approver token<input type="password" value={token} autoComplete="off" onChange={(e) => setToken(e.target.value)} /></label>
      </header>

      <Services live={live.data} error={live.error} />

      <div className="columns">
        <nav aria-label="Incidents">
          <form onSubmit={open}>
            <label>Alert<input ref={field} value={alert} placeholder="orders: checkout failures above 5%" onChange={(e) => setAlert(e.target.value)} /></label>
            <div className="row">
              <label>Agent
                <select value={agent} onChange={(e) => setAgent(e.target.value)}>
                  <option value="baseline">Rule-based</option>
                  <option value="llm">LLM</option>
                </select>
              </label>
              <button className="primary" disabled={alert.trim().length < 3 || !token}>Investigate</button>
            </div>
            {error && <p className="error" role="alert">{error}</p>}
          </form>
          {list.error && <p className="error">{list.error}</p>}
          <ul className="incidents">
            {list.data?.map((i) => (
              <li key={i.id}>
                <button aria-current={i.id === id} onClick={() => setPicked(i.id)}>
                  <span>{i.alert}</span>
                  <span className="row"><Badge status={i.status} /><small className="muted">{time(i.created_at)}</small></span>
                </button>
              </li>
            ))}
          </ul>
          {list.data?.length === 0 && <p className="muted">No incidents yet. Enter an alert above to start one.</p>}
        </nav>
        {detail.data && detail.data.id === id
          ? <Incident key={id} incident={detail.data} token={token} onChange={() => { detail.refresh(); list.refresh(); }} />
          : <article className="muted">{detail.error ?? (id ? "Loading…" : "")}</article>}
      </div>
    </main>
  );
}
