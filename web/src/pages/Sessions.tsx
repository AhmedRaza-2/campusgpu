import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, Booking, errorText, GroupStats, LogChunk, RunGroup } from "../api";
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

/** All runs of one parallel-runs booking: where each one runs, how far it is, all results in one download. */
export function RunGroupPage() {
  const { gid = "" } = useParams();
  const { refresh } = useAuth();
  const group = usePoll(() => api.get<RunGroup>(`/api/bookings/groups/${gid}`), 3000, [gid]);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const g = group.data;
  if (!g) return group.error ? <Notice kind="error">{group.error}</Notice> : <p className="muted">Loading the runs</p>;

  const count = (pred: (s: string) => boolean) => g.runs.filter((r) => pred(r.status)).length;
  const finished = count((s) => !OPEN_STATUSES.includes(s as Booking["status"]));
  const running = count((s) => s === "running" || s === "starting");
  const anyOpen = finished < g.runs.length;
  const pcs = new Set(g.runs.filter((r) => r.node).map((r) => r.node!.name));
  const split = g.kind === "split";

  const stopAll = async () => {
    if (!window.confirm("Stop every run that has not finished? Unused time is refunded.")) return;
    setWorking(true);
    setError(null);
    try {
      await api.post(`/api/bookings/groups/${gid}/release`);
      await group.reload();
      await refresh();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setWorking(false);
    }
  };

  return (
    <div className="page">
      <p className="crumbs"><Link to="/sessions">My sessions</Link></p>
      <div className="page__head">
        <div>
          <h1 className="page__title">{g.title}</h1>
          <p className="page__lead">
            {split ? `Split into ${g.runs.length} parts` : `${g.runs.length} runs in parallel`}: {finished} finished, {running} running
            {pcs.size > 0 && ` on ${pcs.size} computer${pcs.size === 1 ? "" : "s"}`}.
          </p>
        </div>
        <div className="actions">
          {finished > 0 && <a className="btn" href={`/api/bookings/groups/${gid}/artifacts`}>Download all results</a>}
          {anyOpen && <button className="btn btn--danger" disabled={working} onClick={stopAll}>{split ? "Stop all parts" : "Stop all runs"}</button>}
        </div>
      </div>
      {error && <Notice kind="error">{error}</Notice>}
      <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={g.runs.length} aria-valuenow={finished}>
        <span style={{ width: `${(100 * finished) / g.runs.length}%` }} />
      </div>
      <ParallelStats stats={g.stats} split={split} />
      <div className="tablewrap">
        <table className="table">
          <thead>
            <tr><th>{split ? "Part" : "Run"}</th>{!split && <th>Arguments</th>}<th>Status</th><th>Runs on</th><th>Exit code</th></tr>
          </thead>
          <tbody>
            {g.runs.map((r, i) => (
              <tr key={r.id}>
                <td>
                  <Link to={`/sessions/${r.id}`}>{split ? `Part ${(r.part || i + 1)} (slice ${(r.part || i + 1) - 1})` : `Run ${r.part || i + 1}`}</Link>
                  {r.attempt > 1 && <span className="table__sub">Re-run {r.attempt - 1}x after a computer went offline</span>}
                </td>
                {!split && <td><code>{r.args}</code></td>}
                <td><StatusChip status={r.status} /></td>
                <td>{r.node ? `${r.node.name}${r.gpus.length ? `, GPU ${r.gpus.map((x) => x.index).join(", ")}` : ""}` : r.eta_at ? `Waiting, expected ${fmtIn(r.eta_at)}` : "Waiting for a GPU"}</td>
                <td>{r.exit_code ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="small muted">
        {split
          ? "Each part runs the same script on its own slice of the data, on its own GPU, at the same time. The download merges every part's results.csv into combined_results.csv."
          : "Each run gets its own GPU on whichever computer is free, so they run at the same time. The download has every run's results, a summary.csv, and results.csv with every run's result.json side by side."}
        {" "}If a computer goes offline in the middle, its {split ? "part" : "run"} starts again on another GPU automatically.
      </p>
    </div>
  );
}

function fmtSecs(s: number): string {
  return s < 60 ? `${Math.round(s)} s` : fmtDuration(s / 60);
}

/** Speed-up versus one GPU doing every part in turn, and why it is not perfect. */
function ParallelStats({ stats, split }: { stats: GroupStats; split: boolean }) {
  if (stats.speedup === null) return null;
  const noun = split ? "parts" : "runs";
  return (
    <section className="pstats" aria-label="How the parallel run went">
      <div className="pstats__main">
        <span className="pstats__big">{stats.speedup.toFixed(1)}x</span>
        <span>
          faster than one GPU{stats.done ? "" : " so far"}: {fmtSecs(stats.wall_s)} instead of about {fmtSecs(stats.busy_s)}
        </span>
      </div>
      <dl className="pstats__facts">
        <div><dt>Efficiency</dt><dd>{Math.round((stats.efficiency ?? 0) * 100)}% of the ideal {stats.parts}x</dd></div>
        {stats.imbalance !== null && (
          <div><dt>Slowest part</dt><dd>{stats.imbalance <= 1.1 ? `even (${stats.imbalance}x the average)` : `${stats.imbalance}x the average ${noun.slice(0, -1)}`}</dd></div>
        )}
        <div><dt>Waited for GPUs</dt><dd>{fmtSecs(stats.wait_s)}</dd></div>
        {stats.retries > 0 && <div><dt>Re-runs</dt><dd>{stats.retries} ({fmtSecs(stats.wasted_s)} of GPU time lost with offline computers)</dd></div>}
      </dl>
    </section>
  );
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

  const keepAlive = async () => {
    setWorking(true);
    setActionError(null);
    try {
      await api.post(`/api/bookings/${id}/keepalive`);
      await booking.reload();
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
      {b.group_id && (
        <p className="small">This is one of several parallel runs. <Link to={`/runs/${b.group_id}`}>See all runs</Link></p>
      )}
      {b.attempt > 1 && (
        <Notice kind="info">
          The computer this session started on went away, so it continues on another GPU (attempt {b.attempt}).
          {b.command ? " It starts from the last checkpoint your script saved in the output folder, if it saved one." : ""}
          {" "}What the earlier attempt cost was paid back, so you pay for one run.{" "}
          {b.retry_of && <Link to={`/sessions/${b.retry_of}`}>See the earlier attempt</Link>}
        </Notice>
      )}
      {b.retried_by && (
        <Notice kind="info">
          This computer went away, so the job was moved to another GPU. <Link to={`/sessions/${b.retried_by}`}>Follow it there</Link>
        </Notice>
      )}
      {b.status === "running" && b.idle_release_at && (
        <Notice kind="warn">
          Your GPU has not been used for a while. The session will be released at {fmtTime(b.idle_release_at)} so others can use
          the GPU, and the unused time will be refunded.{" "}
          <button type="button" className="linkbtn" disabled={working} onClick={keepAlive}>I'm still using it</button>
        </Notice>
      )}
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
