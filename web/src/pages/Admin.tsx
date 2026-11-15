import { FormEvent, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, Booking, CodeInfo, errorText, Me, NodeInfo } from "../api";
import { useAuth } from "../App";
import { CopyButton, Empty, Notice, SetupLinkPanel, StatusChip, UtilChart } from "../components";
import { cx, fmtAgo, fmtTime, fmtWhen, shortGpuName, usePoll } from "../util";

interface AdminOverview {
  gpus: number;
  series: { ts: string; gpu_hours: number; utilization: number }[];
  revenue_24h: number;
  revenue_7d: number;
  bookings: { queued: number; running: number; scheduled: number; completed: number; failed: number };
  users: { total: number; by_role: Record<string, number>; pending: number };
  avg_wait_min: number;
  utilization_now: number;
}

interface EventRow { id: number; ts: string; level: string; kind: string; message: string }
interface SettingsInfo { values: Record<string, string>; meta: Record<string, { default: string; label: string; kind: string; help: string }> }

const TABS = [
  ["overview", "Overview"],
  ["nodes", "Lab PCs"],
  ["people", "People"],
  ["settings", "Settings"],
  ["activity", "Activity"],
] as const;

export default function Admin() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "overview";
  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">Admin</h1>
          <p className="page__lead">Run the pool: connect lab PCs, approve people, set prices and rules.</p>
        </div>
      </div>
      <div className="tabs" role="tablist" aria-label="Admin sections">
        {TABS.map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={cx("tab", tab === key && "tab--on")} onClick={() => setParams({ tab: key })}>
            {label}
          </button>
        ))}
      </div>
      {tab === "overview" && <OverviewTab />}
      {tab === "nodes" && <NodesTab />}
      {tab === "people" && <PeopleTab />}
      {tab === "settings" && <SettingsTab />}
      {tab === "activity" && <ActivityTab />}
    </div>
  );
}

/* ---------- overview ---------------------------------------------------------------------- */
function OverviewTab() {
  const ov = usePoll(() => api.get<AdminOverview>("/api/admin/overview"), 10000);
  const open = usePoll(() => api.get<Booking[]>("/api/admin/bookings?status=open"), 5000);
  const [error, setError] = useState<string | null>(null);

  const stop = async (b: Booking) => {
    if (!window.confirm(`Stop "${b.title}" by ${b.user?.email}? Bookings that have not started are fully refunded.`)) return;
    try {
      await api.post(`/api/admin/bookings/${b.id}/stop`);
      open.reload();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const o = ov.data;
  return (
    <>
      {ov.error && <Notice kind="error">{ov.error}</Notice>}
      {o && (
        <dl className="readout">
          <div><dt>GPUs in the pool</dt><dd>{o.gpus}</dd></div>
          <div><dt>In use right now</dt><dd>{o.utilization_now}%</dd></div>
          <div><dt>Running jobs</dt><dd>{o.bookings.running}</dd></div>
          <div><dt>Waiting in the queue</dt><dd>{o.bookings.queued}</dd></div>
          <div><dt>Average wait</dt><dd>{o.avg_wait_min} min</dd></div>
          <div><dt>Credits earned, 24 h</dt><dd>{o.revenue_24h}</dd></div>
          <div><dt>Credits earned, 7 days</dt><dd>{o.revenue_7d}</dd></div>
          <div>
            <dt>Waiting for approval</dt>
            <dd>{o.users.pending > 0 ? <Link to="/admin?tab=people">{o.users.pending} people</Link> : "Nobody"}</dd>
          </div>
        </dl>
      )}
      {o && <section className="section"><UtilChart series={o.series} /></section>}
      <section className="section">
        <h2 className="section__title">Open bookings</h2>
        {error && <Notice kind="error">{error}</Notice>}
        {open.data && open.data.length === 0 && <Empty title="No open bookings." />}
        {open.data && open.data.length > 0 && (
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>Status</th><th>Session</th><th>Who</th><th>Lab PC</th><th>When</th><th /></tr></thead>
              <tbody>
                {open.data.map((b) => (
                  <tr key={b.id}>
                    <td><StatusChip status={b.status} /></td>
                    <td>{b.title}<span className="table__sub">{b.gpu_count} GPU, {b.workload_type === "jupyter" ? "JupyterLab" : "script"}</span></td>
                    <td>{b.user?.email}<span className="table__sub">{b.user?.role}</span></td>
                    <td>{b.node?.name ?? "Queue"}</td>
                    <td>{b.start_at ? `${fmtWhen(b.start_at)} to ${fmtTime(b.end_at)}` : "Not started"}</td>
                    <td className="num"><button className="btn btn--ghost btn--small" onClick={() => stop(b)}>Stop</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

/* ---------- lab PCs ------------------------------------------------------------------------- */
function NodesTab() {
  const nodes = usePoll(() => api.get<NodeInfo[]>("/api/admin/nodes"), 5000);
  const codes = usePoll(() => api.get<CodeInfo[]>("/api/admin/enrollment-codes"), 15000);
  const [label, setLabel] = useState("");
  const [installMl, setInstallMl] = useState(true);
  const [noAdmin, setNoAdmin] = useState(false);
  const [made, setMade] = useState<CodeInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  const createCode = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      setMade(await api.post<CodeInfo>("/api/admin/enrollment-codes", { label, install_ml: installMl, no_admin: noAdmin }));
      codes.reload();
    } catch (err) {
      setError(errorText(err));
    }
  };

  const patch = async (n: NodeInfo, body: Record<string, unknown>) => {
    setError(null);
    try {
      await api.patch(`/api/admin/nodes/${n.id}`, body);
      nodes.reload();
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <>
      <section className="section enroll">
        <h2 className="section__title">Add a lab PC</h2>
        <p className="small">Make a setup link, then open it on the PC that has the GPU. Nothing needs to be copied by hand, and the lab PC can be on any network.</p>
        <form className="row row--end" onSubmit={createCode}>
          <label className="field">
            <span className="field__label">Lab or room</span>
            <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="For example: CS Lab 2" />
          </label>
          <label className="check">
            <input type="checkbox" checked={installMl} onChange={(e) => setInstallMl(e.target.checked)} />
            <span>Also install PyTorch and JupyterLab (about 3 GB)</span>
          </label>
          <label className="check">
            <input type="checkbox" checked={noAdmin} onChange={(e) => setNoAdmin(e.target.checked)} />
            <span>No administrator rights on that PC</span>
          </label>
          <button className="btn btn--primary">Create setup link</button>
        </form>
        {made && (
          <>
            <SetupLinkPanel made={made} statusUrl={`/api/admin/enrollment-codes/${made.code}`} />
            <details>
              <summary className="small">Install by hand from a copy of the agent folder</summary>
              <p className="small">Code <strong className="code">{made.code}</strong>. In PowerShell as administrator, from the <code>agent</code> folder:</p>
              <div className="cmdline"><code>{made.installer_command}</code><CopyButton text={made.installer_command} /></div>
            </details>
          </>
        )}
        {codes.data && codes.data.length > 0 && (
          <p className="small muted">Unused codes: {codes.data.map((c) => `${c.code}${c.label ? ` (${c.label})` : ""}`).join(", ")}</p>
        )}
      </section>

      {error && <Notice kind="error">{error}</Notice>}
      {nodes.data && nodes.data.length === 0 && <Empty title="No lab PCs yet." />}
      {nodes.data && nodes.data.length > 0 && (
        <div className="tablewrap">
          <table className="table table--nodes">
            <thead>
              <tr><th>Lab PC</th><th>GPUs</th><th>Seen</th><th>Rate per GPU-hour</th><th>State</th><th>Outside users</th><th>Agent</th></tr>
            </thead>
            <tbody>
              {nodes.data.map((n) => (
                <tr key={n.id}>
                  <td>
                    <span className={cx("led", n.status === "online" ? "led--free" : n.status === "maintenance" ? "led--busy" : "led--off")} aria-hidden="true" /> {n.name}
                    <span className="table__sub">{n.lab || "No lab set"}, {n.hostname}</span>
                    {n.owner_email && <span className="table__sub">Shared by {n.owner_email}</span>}
                  </td>
                  <td>{n.gpus.length ? n.gpus.map((g) => `${shortGpuName(g.name)} (${g.state})`).join(", ") : "None reported"}</td>
                  <td>{n.status === "online" ? "Online" : `Offline, last seen ${fmtAgo(n.last_seen)}`}</td>
                  <td>
                    <input
                      className="input--small"
                      type="number"
                      min={0}
                      defaultValue={n.rate}
                      aria-label={`Rate for ${n.name}`}
                      onBlur={(e) => Number(e.target.value) !== n.rate && patch(n, { rate: Number(e.target.value) })}
                    />
                  </td>
                  <td>
                    <select value={n.admin_state} aria-label={`State of ${n.name}`} onChange={(e) => patch(n, { admin_state: e.target.value })}>
                      <option value="active">In the pool</option>
                      <option value="maintenance">Maintenance</option>
                      <option value="disabled">Switched off</option>
                    </select>
                  </td>
                  <td>
                    <label className="check">
                      <input type="checkbox" checked={n.allow_external} onChange={(e) => patch(n, { allow_external: e.target.checked })} />
                      Allowed
                    </label>
                  </td>
                  <td>{(n.agent_version || "?").split("+")[0]}{n.agent_outdated && <> <span className="chip chip--warn" title="Older agent code than this server hands out. Open Share a GPU or run the update on that PC.">Update available</span></>}<span className="table__sub">{n.runner === "docker" ? "Docker" : "Native"}{n.gpu_source === "simulated" ? ", simulated GPUs" : ""}{n.tunnel ? ", tunnel up" : ""}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="small muted">Maintenance keeps running jobs but takes no new bookings; reservations move to other lab PCs. Allow outside users only on PCs that run jobs in Docker.</p>
    </>
  );
}

/* ---------- people ---------------------------------------------------------------------------- */
function PeopleTab() {
  const { me } = useAuth();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState({ q: "", status: "" });
  const users = usePoll(() => api.get<Me[]>(`/api/admin/users?q=${encodeURIComponent(query.q)}&status=${query.status}`), 0, [query]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setQuery({ q, status }), 300);
    return () => window.clearTimeout(t);
  }, [q, status]);

  const patch = async (u: Me, body: Record<string, unknown>) => {
    setError(null);
    try {
      await api.patch(`/api/admin/users/${u.id}`, body);
      users.reload();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const adjust = async (u: Me) => {
    const raw = window.prompt(`Add or remove credits for ${u.email}. Use a minus sign to remove.`, "100");
    if (!raw) return;
    const amount = Number(raw);
    if (!Number.isInteger(amount) || amount === 0) return setError("Enter a whole number other than zero.");
    try {
      await api.post(`/api/admin/users/${u.id}/credits`, { amount, note: `Adjusted by ${me.email}` });
      users.reload();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <>
      <div className="row row--end">
        <label className="field">
          <span className="field__label">Search</span>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Email or name" />
        </label>
        <label className="field">
          <span className="field__label">Show</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Everyone</option>
            <option value="pending">Waiting for approval</option>
            <option value="active">Active</option>
            <option value="blocked">Blocked</option>
          </select>
        </label>
      </div>
      {error && <Notice kind="error">{error}</Notice>}
      {users.data && users.data.length === 0 && <Empty title="Nobody matches." />}
      {users.data && users.data.length > 0 && (
        <div className="tablewrap">
          <table className="table">
            <thead><tr><th>Person</th><th>Role</th><th>Account</th><th className="num">Balance</th><th>Credit line</th><th /></tr></thead>
            <tbody>
              {users.data.map((u) => (
                <tr key={u.id}>
                  <td>{u.name}<span className="table__sub">{u.email}</span></td>
                  <td>
                    <select value={u.role} onChange={(e) => patch(u, { role: e.target.value })} aria-label={`Role of ${u.email}`}>
                      <option value="student">Student</option>
                      <option value="faculty">Faculty</option>
                      <option value="external">Outside user</option>
                      <option value="admin">Admin</option>
                    </select>
                  </td>
                  <td>
                    <select value={u.status} onChange={(e) => patch(u, { status: e.target.value })} aria-label={`Account of ${u.email}`}>
                      <option value="active">Active</option>
                      <option value="pending">Waiting for approval</option>
                      <option value="blocked">Blocked</option>
                    </select>
                  </td>
                  <td className="num">{u.balance}</td>
                  <td>
                    <input className="input--small" type="number" min={0} defaultValue={u.credit_limit} aria-label={`Credit line of ${u.email}`}
                      onBlur={(e) => Number(e.target.value) !== u.credit_limit && patch(u, { credit_limit: Number(e.target.value) })} />
                  </td>
                  <td className="num">
                    <button className="btn btn--ghost btn--small" onClick={() => adjust(u)}>Adjust credits</button>
                    {u.sign_in === "password" && (
                      <button className="btn btn--ghost btn--small"
                        onClick={() => window.confirm(`Reset the password of ${u.email}? They choose a new one with the invite key.`) && patch(u, { reset_password: true })}>
                        Reset password
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="small muted">A credit line lets faculty or departments go below zero up to that amount.</p>
    </>
  );
}

/* ---------- settings ------------------------------------------------------------------------------ */
function SettingsTab() {
  const [info, setInfo] = useState<SettingsInfo | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);

  useEffect(() => {
    api.get<SettingsInfo>("/api/admin/settings").then((s) => { setInfo(s); setValues(s.values); }).catch((e) => setMsg({ kind: "error", text: errorText(e) }));
  }, []);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!info) return;
    const changed = Object.fromEntries(Object.entries(values).filter(([k, v]) => v !== info.values[k]));
    if (Object.keys(changed).length === 0) return setMsg({ kind: "success", text: "Nothing changed." });
    try {
      const s = await api.put<SettingsInfo>("/api/admin/settings", changed);
      setInfo(s);
      setValues(s.values);
      setMsg({ kind: "success", text: `Saved ${Object.keys(changed).length} setting${Object.keys(changed).length > 1 ? "s" : ""}.` });
    } catch (err) {
      setMsg({ kind: "error", text: errorText(err) });
    }
  };

  if (!info) return msg ? <Notice kind={msg.kind}>{msg.text}</Notice> : <p className="muted">Loading settings</p>;
  return (
    <form className="settings" onSubmit={save}>
      {Object.entries(info.meta).map(([key, m]) => (
        <label className="field settings__field" key={key}>
          <span className="field__label">{m.label}</span>
          {m.kind.startsWith("choice:") ? (
            <select value={values[key]} onChange={(e) => setValues({ ...values, [key]: e.target.value })}>
              {m.kind.slice(7).split("|").map((c) => <option key={c} value={c}>{c.replace("_", " ")}</option>)}
            </select>
          ) : (
            <input type="number" value={values[key]} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />
          )}
          {m.help && <span className="field__hint">{m.help}</span>}
        </label>
      ))}
      <div className="settings__save">
        {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        <button className="btn btn--primary">Save settings</button>
      </div>
    </form>
  );
}

/* ---------- activity -------------------------------------------------------------------------------- */
function ActivityTab() {
  const events = usePoll(() => api.get<EventRow[]>("/api/admin/events?limit=200"), 5000);
  if (events.error) return <Notice kind="error">{events.error}</Notice>;
  if (!events.data) return <p className="muted">Loading activity</p>;
  if (events.data.length === 0) return <Empty title="Nothing has happened yet." />;
  return (
    <ol className="feed">
      {events.data.map((e) => (
        <li key={e.id} className={cx("feed__item", `feed__item--${e.level}`)}>
          <time dateTime={e.ts}>{fmtWhen(e.ts)}</time>
          <span className="feed__kind">{e.kind}</span>
          <span className="feed__msg">{e.message}</span>
        </li>
      ))}
    </ol>
  );
}

