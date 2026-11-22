import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, Booking, errorText, ExtendInfo, GroupStats, LogChunk, RunGroup } from "../api";
import { useAuth } from "../App";
import { Empty, Notice, StatusChip } from "../components";
import { OPEN_STATUSES, STATUS_LABEL, credits, cx, fmtDuration, fmtIn, fmtTime, fmtWhen, shortGpuName, usePoll } from "../util";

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
          <p className="page__lead">Open one to start JupyterLab, follow a script or download results.</p>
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
        {split ? "Download all results gives one merged table of every part." : "Download all results gives every run's files and one summary table."}
        {" "}If a computer goes offline, its {split ? "part" : "run"} starts again on another GPU by itself.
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

function minutesUntil(iso: string | null): number {
  return iso ? Math.max(0, Math.round((new Date(iso).getTime() - Date.now()) / 60000)) : 0;
}

/** The one panel that says what is happening now and what to do next. */
function SessionNow({ b, working, act, keepAlive }: {
  b: Booking;
  working: boolean;
  act: (what: "cancel" | "release") => void;
  keepAlive: () => void;
}) {
  const notebook = b.workload_type === "jupyter";
  const where = b.node ? b.node.name : "a lab PC";
  const left = minutesUntil(b.end_at);

  if (b.status === "queued") {
    return (
      <section className="now" aria-label="What is happening">
        <p className="now__title">Waiting for a free GPU</p>
        <p className="now__text">
          {b.eta_at ? `A GPU should be free ${fmtIn(b.eta_at)} (${fmtWhen(b.eta_at)}).` : "You start as soon as a matching GPU is free."}{" "}
          Nothing is charged while you wait, and you can close this page.
          {notebook && " When it starts, come back here to open JupyterLab."}
        </p>
        <div className="now__actions">
          <button className="btn btn--danger" disabled={working} onClick={() => act("cancel")}>Leave the queue</button>
        </div>
      </section>
    );
  }
  if (b.status === "scheduled") {
    return (
      <section className="now" aria-label="What is happening">
        <p className="now__title">Booked for {fmtWhen(b.start_at)} to {fmtTime(b.end_at)}</p>
        <p className="now__text">
          {notebook
            ? `At that time, open this page and click Open JupyterLab. If nobody opens it soon after the start, the GPU goes back to the pool and the unused time is refunded.`
            : `Your script starts by itself on ${where}. You do not need to be online; the results wait for you here.`}
        </p>
        <div className="now__actions">
          <button className="btn btn--danger" disabled={working} onClick={() => act("cancel")}>Cancel booking</button>
        </div>
      </section>
    );
  }
  if (b.status === "starting" || (b.status === "running" && notebook && !b.session_url)) {
    return (
      <section className="now now--live" aria-label="What is happening">
        <p className="now__title">Starting on {where}</p>
        <p className="now__text">{notebook ? "JupyterLab is starting on the lab PC. The Open button appears here in a few seconds." : "Your script is being copied to the lab PC and started."}</p>
      </section>
    );
  }
  if (b.status === "running") {
    const noShow = b.idle_reason === "no_show" && b.idle_release_at;
    const idle = b.idle_reason === "idle" && b.idle_release_at;
    return (
      <section className={cx("now", noShow || idle ? "now--warn" : "now--live")} aria-label="What is happening">
        <p className="now__title">
          {notebook ? "Your GPU is ready" : "Running"}
          <span className="now__clock">{fmtDuration(left)} left, until {fmtTime(b.end_at)}</span>
        </p>
        {noShow && (
          <p className="now__alert">
            Open JupyterLab before {fmtTime(b.idle_release_at)}. Otherwise the GPU goes back to the pool and the unused time is refunded.
          </p>
        )}
        {idle && (
          <p className="now__alert">
            Nothing has happened in this session for a while. It will be released at {fmtTime(b.idle_release_at)} and the unused time refunded.{" "}
            <button type="button" className="btn btn--small" disabled={working} onClick={keepAlive}>I'm still here</button>
          </p>
        )}
        <p className="now__text">
          {notebook
            ? `JupyterLab runs on the GPU of ${where}; your browser only shows it, so there is nothing to install. Closing the tab does not stop it: come back here to open it again. Files in its folder are saved as your results when the session ends.`
            : `Your script runs on ${where}. You can close this page: it keeps running, and the results wait for you here. The output below is live.`}
        </p>
        <div className="now__actions">
          {notebook && b.session_url && (
            <a className="btn btn--primary btn--large" href={b.session_url} target="_blank" rel="noopener">Open JupyterLab</a>
          )}
          <button className="btn btn--danger" disabled={working} onClick={() => act("release")}>Stop now and get the rest back</button>
        </div>
      </section>
    );
  }
  if (b.status === "stopping") {
    return (
      <section className="now" aria-label="What is happening">
        <p className="now__title">Stopping</p>
        <p className="now__text">{b.end_reason || "The lab PC is ending the session"}. Your files are being saved as results.</p>
      </section>
    );
  }
  const good = b.status === "completed";
  return (
    <section className={cx("now", !good && "now--ended")} aria-label="What happened">
      <p className="now__title">{STATUS_LABEL[b.status] ?? b.status}</p>
      <p className="now__text">
        {b.end_reason}{b.end_reason && !b.end_reason.endsWith(".") ? "." : ""}
        {b.refunded > 0 && ` ${credits(b.refunded)} came back to you.`}
        {!b.has_artifacts && (notebook ? " No files were saved." : " No results were saved: write them to the output folder next time.")}
      </p>
      <div className="now__actions">
        {b.has_artifacts && <a className="btn btn--primary" href={`/api/bookings/${b.id}/artifacts`}>Download results</a>}
        <Link className="btn" to="/book">Book again</Link>
      </div>
    </section>
  );
}

/** "Need more time?": steps that fit before the next booking on the same GPUs, each with its price. */
function AddTime({ b, onDone }: { b: Booking; onDone: () => void }) {
  const { refresh } = useAuth();
  const [info, setInfo] = useState<ExtendInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  useEffect(() => {
    let live = true;
    api.get<ExtendInfo>(`/api/bookings/${b.id}/extend`).then((v) => { if (live) setInfo(v); }).catch(() => undefined);
    return () => { live = false; };
  }, [b.id, b.end_at, b.status]);
  if (!info) return null;
  const add = async (minutes: number, price: number) => {
    if (!window.confirm(`Add ${fmtDuration(minutes)} for ${credits(price)}?`)) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.post<Booking>(`/api/bookings/${b.id}/extend`, { minutes, end_at: b.end_at });
      setMsg({ kind: "success", text: `Added ${fmtDuration(minutes)}. It now ends at ${fmtTime(r.end_at)}.` });
      await refresh();
      onDone();
    } catch (e) {
      setMsg({ kind: "error", text: errorText(e) });
      onDone();
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="addtime" aria-labelledby="addtime-title">
      <h2 className="addtime__title" id="addtime-title">Need more time?</h2>
      {info.options.length === 0 ? (
        <p className="small muted">Someone has booked this GPU right after you, so no time can be added.</p>
      ) : (
        <div className="addtime__opts">
          {info.options.map((o) => (
            <button key={o.minutes} type="button" className="btn btn--small" disabled={busy} onClick={() => add(o.minutes, o.price)}>
              +{fmtDuration(o.minutes)} <span className="muted">{credits(o.price)}</span>
            </button>
          ))}
        </div>
      )}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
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
  const notebook = b.workload_type === "jupyter";
  const act = async (what: "cancel" | "release") => {
    const question = what === "cancel"
      ? "Cancel this booking? It is free until 15 minutes before the start; after that half is refunded."
      : "Stop now and give the GPU back? Unused 15-minute blocks are refunded, and your files are saved as results.";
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

  const output = (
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
  );

  return (
    <div className="page page--narrow">
      <p className="crumbs"><Link to="/sessions">My sessions</Link></p>
      <div className="page__head">
        <div>
          <h1 className="page__title">{b.title}</h1>
          <p className="page__lead"><StatusChip status={b.status} /> <span className="muted">{notebook ? "JupyterLab" : "Script"}, {gpuText(b)}</span></p>
        </div>
      </div>
      {actionError && <Notice kind="error">{actionError}</Notice>}
      {b.attempt > 1 && (
        <Notice kind="info">
          The computer this first ran on went offline, so it continues here (attempt {b.attempt})
          {b.command ? ", from the last checkpoint your script saved in the output folder" : ""}. You pay for one run.{" "}
          {b.retry_of && <Link to={`/sessions/${b.retry_of}`}>Earlier attempt</Link>}
        </Notice>
      )}
      {b.retried_by && (
        <Notice kind="info">
          This computer went offline, so the job moved to another GPU. <Link to={`/sessions/${b.retried_by}`}>Follow it there</Link>
        </Notice>
      )}
      {b.group_id && <p className="small">One of several runs started together. <Link to={`/runs/${b.group_id}`}>See all of them</Link></p>}

      <SessionNow b={b} working={working} act={act} keepAlive={keepAlive} />
      {["scheduled", "starting", "running"].includes(b.status) && <AddTime b={b} onDone={booking.reload} />}

      <dl className="facts facts--wide">
        <dt>Lab PC</dt>
        <dd>{b.node ? `${b.node.name}${b.node.lab ? `, ${b.node.lab}` : ""}` : "Chosen when it starts"}</dd>
        <dt>GPU</dt>
        <dd>{gpuText(b)}{b.gpus.length > 0 && ` (number ${b.gpus.map((g) => g.index).join(" and ")})`}</dd>
        <dt>Time</dt>
        <dd>{b.start_at ? `${fmtWhen(b.start_at)} to ${fmtTime(b.end_at)}` : `${fmtDuration(b.duration_min)} once it starts`}</dd>
        {!notebook && (<><dt>Command</dt><dd><code className="cmd">{b.command}</code></dd></>)}
        {b.bundle_name && (<><dt>Your files</dt><dd>{b.bundle_name}</dd></>)}
        <dt>Cost</dt>
        <dd>
          {b.status === "queued" ? `${credits(b.price_hold)} held, not charged yet` : credits(b.price - b.refunded)}
          {b.refunded > 0 && <span className="muted"> ({credits(b.price)} paid, {credits(b.refunded)} back)</span>}
        </dd>
      </dl>

      {notebook ? (
        (logs.text || !open) && (
          <details className="section techlog">
            <summary className="small">JupyterLab's own log (for fixing problems)</summary>
            {output}
          </details>
        )
      ) : (
        <section className="section">
          <div className="section__row">
            <h2 className="section__title">Output</h2>
            <span className="small muted">{logs.done ? "Complete" : open ? "Live" : ""}</span>
          </div>
          {output}
        </section>
      )}
    </div>
  );
}
