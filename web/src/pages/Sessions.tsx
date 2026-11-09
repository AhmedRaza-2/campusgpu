import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, Booking, errorText, LogChunk } from "../api";
import { useAuth } from "../App";
import { Empty, Notice, StatusChip } from "../components";
import { OPEN_STATUSES, credits, cx, fmtDuration, fmtIn, fmtTime, fmtWhen, shortGpuName, usePoll } from "../util";

function gpuText(b: Booking): string {
  if (!b.gpus.length) return `${b.gpu_count} GPU${b.gpu_count > 1 ? "s" : ""}`;
  const name = shortGpuName(b.gpus[0].name);
  return `${b.gpus.length} × ${name}`;
}

function whenText(b: Booking): string {
  switch (b.status) {
    case "queued":
      return b.eta_at ? `Expected ${fmtWhen(b.eta_at)}` : "Waiting for a matching GPU";
    case "scheduled":
      return `Starts ${fmtWhen(b.start_at)}`;
    case "starting":
    case "running":
    case "stopping":
      return `Until ${fmtTime(b.end_at)}`;
    default:
      return b.finished_at ? `Ended ${fmtWhen(b.finished_at)}` : fmtWhen(b.created_at);
  }
}

function netCost(b: Booking): string {
  if (b.status === "queued") return `${credits(b.price_hold)} held`;
  return credits(b.price - b.refunded);
}

export function Sessions() {
  const [scope, setScope] = useState<"open" | "all">("all");
  const list = usePoll(() => api.get<Booking[]>(`/api/bookings?scope=${scope}`), 4000, [scope]);
  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">My sessions</h1>
          <p className="page__lead">Everything you have booked, newest first.</p>
        </div>
        <Link to="/book" className="btn btn--primary">Book a GPU</Link>
      </div>
      <div className="tabs" role="tablist" aria-label="Which sessions">
        <button role="tab" aria-selected={scope === "all"} className={cx("tab", scope === "all" && "tab--on")} onClick={() => setScope("all")}>All</button>
        <button role="tab" aria-selected={scope === "open"} className={cx("tab", scope === "open" && "tab--on")} onClick={() => setScope("open")}>Open only</button>
      </div>
      {list.error && <Notice kind="error">{list.error}</Notice>}
      {list.data && list.data.length === 0 && (
        <Empty title={scope === "open" ? "Nothing is booked right now." : "You have not booked a GPU yet."}>
          <p><Link to="/book">Book your first GPU</Link>. New accounts come with free credits.</p>
        </Empty>
      )}
      {list.data && list.data.length > 0 && (
        <div className="tablewrap">
          <table className="table table--sessions">
            <thead>
              <tr><th>Status</th><th>Session</th><th>GPUs</th><th>Lab PC</th><th>When</th><th className="num">Cost</th></tr>
            </thead>
            <tbody>
              {list.data.map((b) => (
                <tr key={b.id}>
                  <td><StatusChip status={b.status} /></td>
                  <td><Link to={`/sessions/${b.id}`} className="rowlink">{b.title}</Link><span className="table__sub">{b.workload_type === "jupyter" ? "JupyterLab" : "Script"}, {fmtDuration(b.duration_min)}</span></td>
                  <td>{gpuText(b)}</td>
                  <td>{b.node?.name ?? "Not assigned yet"}</td>
                  <td>{whenText(b)}</td>
                  <td className="num">{netCost(b)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function useLogs(id: string) {
  const [text, setText] = useState("");
  const [done, setDone] = useState(false);
  useEffect(() => {
    let alive = true;
    let offset = 0;
    let timer: number | undefined;
    setText("");
    setDone(false);
    const step = async () => {
      try {
        const chunk = await api.get<LogChunk>(`/api/bookings/${id}/logs?offset=${offset}`);
        if (!alive) return;
        if (chunk.data) setText((prev) => (prev + chunk.data).slice(-1_000_000));
        offset = chunk.next;
        if (chunk.done) {
          setDone(true);
          return;
        }
        timer = window.setTimeout(step, chunk.next < chunk.size ? 50 : 1500);
      } catch {
        if (alive) timer = window.setTimeout(step, 4000);
      }
    };
    step();
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
    };
  }, [id]);
  return { text, done };
}

export function SessionDetail() {
  const { id = "" } = useParams();
  const { refresh } = useAuth();
  const booking = usePoll(() => api.get<Booking>(`/api/bookings/${id}`), 3000, [id]);
  const logs = useLogs(id);
  const [actionError, setActionError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const pre = useRef<HTMLPreElement>(null);
  const stick = useRef(true);

  useLayoutEffect(() => {
    const el = pre.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [logs.text]);

  const b = booking.data;
  if (!b) return booking.error ? <Notice kind="error">{booking.error}</Notice> : <p className="muted">Loading the session</p>;

  const open = OPEN_STATUSES.includes(b.status);
  const act = async (what: "cancel" | "release") => {
    const question = what === "cancel"
      ? "Cancel this booking? It is free until 15 minutes before the start; after that half is refunded."
      : "Stop the job and give the GPUs back? Unused 15-minute blocks are refunded.";
    if (!window.confirm(question)) return;
    setWorking(true);
    setActionError(null);
    try {
      await api.post(`/api/bookings/${id}/${what}`);
      await booking.reload();
      await refresh();
    } catch (e) {
      setActionError(errorText(e));
    } finally {
      setWorking(false);
    }
  };

  const minutesLeft = b.end_at ? Math.max(0, (new Date(b.end_at).getTime() - Date.now()) / 60000) : 0;

  return (
    <div className="page">
      <p className="crumbs"><Link to="/sessions">My sessions</Link></p>
      <div className="page__head">
        <div>
          <h1 className="page__title">{b.title}</h1>
          <p className="page__lead"><StatusChip status={b.status} /> {b.end_reason && !open ? <span className="muted">{b.end_reason}</span> : null}</p>
        </div>
        <div className="actions">
          {b.workload_type === "jupyter" && b.session_url && (
            <a className="btn btn--primary" href={b.session_url} target="_blank" rel="noopener">Open JupyterLab</a>
          )}
          {b.has_artifacts && <a className="btn" href={`/api/bookings/${b.id}/artifacts`}>Download results</a>}
          {(b.status === "queued" || b.status === "scheduled") && (
            <button className="btn btn--danger" disabled={working} onClick={() => act("cancel")}>{b.status === "queued" ? "Leave the queue" : "Cancel booking"}</button>
          )}
          {(b.status === "starting" || b.status === "running") && (
            <button className="btn btn--danger" disabled={working} onClick={() => act("release")}>Stop and release GPUs</button>
          )}
        </div>
      </div>
      {actionError && <Notice kind="error">{actionError}</Notice>}
      {b.workload_type === "jupyter" && (b.status === "starting" || (b.status === "running" && !b.session_url)) && (
        <Notice>JupyterLab is starting on the lab PC. The button appears in a few seconds.</Notice>
      )}
      {b.status === "queued" && (
        <Notice>
          All matching GPUs are busy. {b.eta_at ? `A GPU is expected to free up ${fmtIn(b.eta_at)}.` : "You will start as soon as one frees up."} Nothing is charged until then.
        </Notice>
      )}

      <div className="detail">
        <dl className="facts facts--wide">
          <dt>Runs on</dt>
          <dd>{b.node ? `${b.node.name}${b.node.lab ? `, ${b.node.lab}` : ""}` : "Assigned when it starts"}</dd>
          <dt>GPUs</dt>
          <dd>{gpuText(b)}{b.gpus.length > 0 && ` (GPU ${b.gpus.map((g) => g.index).join(" and ")})`}</dd>
          <dt>Time</dt>
          <dd>
            {b.start_at ? `${fmtWhen(b.start_at)} to ${fmtTime(b.end_at)}` : `${fmtDuration(b.duration_min)} once it starts`}
            {b.status === "running" && ` (${fmtDuration(Math.round(minutesLeft))} left)`}
          </dd>
          <dt>What runs</dt>
          <dd>{b.workload_type === "jupyter" ? "JupyterLab" : <code className="cmd">{b.command}</code>}</dd>
          {b.bundle_name && (<><dt>Your files</dt><dd>{b.bundle_name}</dd></>)}
          <dt>Cost</dt>
          <dd>
            {b.status === "queued" ? `${credits(b.price_hold)} held, not charged yet` : credits(b.price)}
            {b.refunded > 0 && `, ${credits(b.refunded)} refunded`}
          </dd>
          {b.exit_code !== null && (<><dt>Exit code</dt><dd>{b.exit_code}</dd></>)}
        </dl>
        {!open && !b.has_artifacts && (
          <p className="small muted">No results were saved. Files written to the <code>output</code> folder (JupyterLab: your whole folder) come back here as a download.</p>
        )}
      </div>

      <section className="section">
        <div className="section__row">
          <h2 className="section__title">Output</h2>
          <span className="small muted">{logs.done ? "Complete" : open ? "Live" : ""}</span>
        </div>
        <pre
          ref={pre}
          className={cx("console", !logs.text && "console--empty")}
          tabIndex={0}
          aria-label="Program output"
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
          }}
        >
          {logs.text || (open ? "Output appears here once the job starts." : "This job printed nothing.")}
        </pre>
      </section>
    </div>
  );
}
