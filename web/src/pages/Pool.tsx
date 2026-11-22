import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, Booking, errorText, Gpu, NodeInfo, Quote } from "../api";
import { useAuth, useCluster } from "../App";
import { Chassis, Empty, Notice, StatusChip } from "../components";
import { credits, cx, fmtDuration, fmtIn, fmtTime, fmtWhen, newRequestId, usePoll } from "../util";

const QUICK_MINUTES = [30, 60, 120, 240];

/** The shortest path to a GPU: one button, one GPU, JupyterLab in the browser. */
function QuickStart() {
  const { me, refresh } = useAuth();
  const navigate = useNavigate();
  const [minutes, setMinutes] = useState(60);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [requestId] = useState(newRequestId);

  useEffect(() => {
    let cancelled = false;
    api.post<Quote>("/api/quote", { mode: "asap", gpus: 1, minutes, start_at: null, workload_type: "jupyter", min_memory_gb: 0, model: "", node_id: null })
      .then((q) => { if (!cancelled) setQuote(q); })
      .catch((e) => { if (!cancelled) setError(errorText(e)); });
    return () => { cancelled = true; };
  }, [minutes]);

  const start = async () => {
    setBusy(true);
    setError(null);
    const fd = new FormData();
    fd.set("mode", "asap");
    fd.set("gpus", "1");
    fd.set("minutes", String(minutes));
    fd.set("workload_type", "jupyter");
    fd.set("title", "JupyterLab");
    fd.set("request_id", `${requestId}-${minutes}`);
    try {
      const b = await api.post<Booking>("/api/bookings", fd);
      await refresh();
      navigate(`/sessions/${b.id}`);
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };

  const affordable = !quote?.ok || me.balance >= quote.price;
  return (
    <section className="quick" aria-label="Quick start">
      <div className="quick__text">
        <h2 className="section__title">Need a GPU right now?</h2>
        <p className="small">
          {quote?.ok
            ? quote.queued ? "All GPUs are busy. You will join the queue and nothing is charged while you wait." : `A GPU is free. JupyterLab opens in your browser in about a minute, from anywhere: no need to go to the lab. Cost ${credits(quote.price)}.`
            : quote ? quote.message : "Checking what is free."}
        </p>
        {error && <Notice kind="error">{error}</Notice>}
        {!affordable && <p className="small">Not enough credits. <Link to="/credits">Add credits</Link></p>}
      </div>
      <label className="field quick__time">
        <span className="field__label">For how long</span>
        <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          {QUICK_MINUTES.map((m) => <option key={m} value={m}>{fmtDuration(m)}</option>)}
        </select>
      </label>
      <button className="btn btn--primary btn--large" onClick={start} disabled={busy || !quote?.ok || !affordable}>
        {busy ? "Starting" : quote?.ok && quote.queued ? "Join the queue" : "Open JupyterLab"}
      </button>
    </section>
  );
}

export default function Pool() {
  const { me } = useAuth();
  const { overview, error } = useCluster();
  const navigate = useNavigate();
  const mine = usePoll(() => api.get<Booking[]>("/api/bookings?scope=open"), 5000);

  const pick = (g: Gpu) => navigate(`/book?node=${g.node_id}`);

  if (!overview) return error ? <Notice kind="error">{error}</Notice> : <p className="muted">Reading the GPU pool</p>;

  const labs = new Map<string, NodeInfo[]>();
  for (const n of overview.nodes) {
    const key = n.owner_name ? "Computers shared by members" : n.lab || "Other lab PCs";
    labs.set(key, [...(labs.get(key) ?? []), n]);
  }
  const t = overview.totals;

  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">GPU pool</h1>
          <p className="page__lead">
            {t.gpus === 0
              ? "No lab PCs have joined the pool yet."
              : `${t.free} of ${t.gpus} GPUs are free across ${t.nodes_online} online lab PC${t.nodes_online === 1 ? "" : "s"}.`}
            {overview.queue_length > 0 && ` ${overview.queue_length} request${overview.queue_length === 1 ? " is" : "s are"} waiting for a GPU.`}
          </p>
        </div>
        <Link to="/book" className="btn btn--primary">Book a GPU</Link>
      </div>

      {mine.data && mine.data.length > 0 && (
        <section className="mine" aria-label="Your open sessions">
          <h2 className="section__title">Your sessions</h2>
          <ul className="mine__list">
            {mine.data.map((b) => {
              const warn = b.status === "running" && b.idle_release_at;
              return (
                <li key={b.id}>
                  <div className={cx("mine__item", warn && "mine__item--warn")}>
                    <StatusChip status={b.status} />
                    <Link to={`/sessions/${b.id}`} className="mine__title">{b.title}</Link>
                    <span className="mine__when">
                      {warn
                        ? b.idle_reason === "no_show" ? `open it before ${fmtTime(b.idle_release_at)}` : `not in use: released at ${fmtTime(b.idle_release_at)}`
                        : b.status === "queued"
                          ? b.eta_at ? `expected ${fmtIn(b.eta_at)}` : "waiting for a matching GPU"
                          : b.status === "scheduled"
                            ? `starts ${fmtWhen(b.start_at)}`
                            : `until ${fmtTime(b.end_at)}`}
                      {!warn && b.node ? ` on ${b.node.name}` : ""}
                    </span>
                    {b.status === "running" && b.workload_type === "jupyter" && b.session_url
                      ? <a className="btn btn--primary btn--small" href={b.session_url} target="_blank" rel="noopener">Open JupyterLab</a>
                      : <Link className="btn btn--small" to={`/sessions/${b.id}`}>{b.status === "running" ? "Follow" : "Details"}</Link>}
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {overview.nodes.length > 0 && me.status === "active" && <QuickStart />}

      {overview.nodes.length === 0 ? (
        <Empty title="No lab PCs are connected yet.">
          {me.role === "admin" ? (
            <p>Make a setup link and open it on a PC with a GPU. <Link to="/admin?tab=nodes">Add a lab PC</Link></p>
          ) : (
            <p>When a lab admin connects the lab PCs, their GPUs appear here.</p>
          )}
        </Empty>
      ) : (
        [...labs.entries()].map(([lab, nodes]) => (
          <section key={lab} className="lab" aria-label={lab}>
            <h2 className="section__title">{lab}</h2>
            <div className="lab__grid">
              {nodes.map((n) => <Chassis key={n.id} node={n} onPick={me.status === "active" && n.usable !== false ? pick : undefined} />)}
            </div>
          </section>
        ))
      )}
    </div>
  );
}
