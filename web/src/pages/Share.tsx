import { FormEvent, useState } from "react";
import { api, CodeInfo, errorText, SharedNode, ShareInfo } from "../api";
import { Chassis, CopyButton, Notice, SetupLinkPanel } from "../components";
import { credits, cx, fmtWhen, usePoll } from "../util";

/* Sharing hours are stored in UTC minutes after midnight; people think in local time. */
const OFFSET = -new Date().getTimezoneOffset();
const toUtc = (local: number) => (((local - OFFSET) % 1440) + 1440) % 1440;
const toLocal = (utc: number) => (((utc + OFFSET) % 1440) + 1440) % 1440;
const toHHMM = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
const fromHHMM = (s: string) => {
  const [h, m] = s.split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
};

const SHARING: { value: SharedNode["sharing"]; name: string; hint: string }[] = [
  { value: "on", name: "Shared", hint: "Others can book its GPUs. When you use the GPU yourself, new sessions take another free GPU if there is one." },
  { value: "paused", name: "Paused", hint: "Running sessions finish, nothing new starts. Use it while you need the PC yourself." },
  { value: "off", name: "Not shared", hint: "Running sessions finish first, then the computer is yours again. Nobody is cut off." },
];

/** Shown when a shared PC runs older agent code than the website hands out. */
export function UpdateBox({ info }: { info: { update_command: string; update_file_url: string } }) {
  return (
    <Notice kind="warn">
      <strong>Update available.</strong> On that computer, <a href={info.update_file_url}>download the update</a> and double-click it,
      or paste this into PowerShell: <code className="wrap">{info.update_command}</code> <CopyButton text={info.update_command} />
      <span className="table__sub">It keeps the computer's name, settings and earnings, and takes about a minute.</span>
    </Notice>
  );
}

function SharedPc({ node, info, onSaved }: { node: SharedNode; info: ShareInfo; onSaved: () => void }) {
  const [name, setName] = useState(node.name);
  const [deptOnly, setDeptOnly] = useState(node.department !== null);
  const [sharing, setSharing] = useState(node.sharing);
  const [always, setAlways] = useState(node.share_start_min === null);
  const [from, setFrom] = useState(toHHMM(toLocal(node.share_start_min ?? 18 * 60)));
  const [to, setTo] = useState(toHHMM(toLocal(node.share_end_min ?? 8 * 60)));
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    const body: Record<string, unknown> = { name, sharing, department_only: deptOnly };
    if (always) body.always = true;
    else body.hours = { start_min: toUtc(fromHHMM(from)), end_min: toUtc(fromHHMM(to)) };
    try {
      await api.patch(`/api/share/nodes/${node.id}`, body);
      setMsg({ kind: "success", text: "Saved." });
      onSaved();
    } catch (err) {
      setMsg({ kind: "error", text: errorText(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mypc">
      <div className="mypc__side">
      <Chassis node={node} />
      {node.sharing !== "on" && node.running_now > 0 && (
        <Notice kind="info">
          {node.running_now === 1 ? "1 session is" : `${node.running_now} sessions are`} still running and will finish first; nothing new
          starts. {node.returns_at ? `Your GPU is yours again by ${fmtWhen(node.returns_at)} at the latest.` : ""}
        </Notice>
      )}
      {node.agent_outdated && <UpdateBox info={info} />}
      <dl className="mypc__stats">
        <div><dt>Earned</dt><dd>{credits(node.earned)}</dd></div>
        <div><dt>Sessions served</dt><dd>{node.sessions_served}</dd></div>
        <div><dt>GPU-hours served</dt><dd>{node.gpu_hours_served}</dd></div>
        <div><dt>Running now</dt><dd>{node.running_now}</dd></div>
      </dl>
      <details className="mypc__remove">
        <summary className="small">Remove the software from this computer</summary>
        <p className="small">
          First set sharing to <em>Not shared</em>. Then, on that computer, open PowerShell as administrator and run{" "}
          <code>powershell -ExecutionPolicy Bypass -File "$env:TEMP\campusgpu-join\agent\uninstall_agent.ps1"</code>.
        </p>
      </details>
      </div>
      <form className="mypc__edit" onSubmit={save}>
        <fieldset className="group">
          <legend className="group__title">Sharing</legend>
          <div className="choice choice--inline">
            {SHARING.map((s) => (
              <label key={s.value} className={cx("choice__opt", sharing === s.value && "choice__opt--on")}>
                <input type="radio" name={`sharing-${node.id}`} checked={sharing === s.value} onChange={() => setSharing(s.value)} />
                <span className="choice__name">{s.name}</span>
                <span className="choice__hint">{s.hint}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className="group">
          <legend className="group__title">When</legend>
          <div className="choice choice--inline">
            <label className={cx("choice__opt", always && "choice__opt--on")}>
              <input type="radio" name={`hours-${node.id}`} checked={always} onChange={() => setAlways(true)} />
              <span className="choice__name">At any time</span>
              <span className="choice__hint">Best for a PC that is always on.</span>
            </label>
            <label className={cx("choice__opt", !always && "choice__opt--on")}>
              <input type="radio" name={`hours-${node.id}`} checked={!always} onChange={() => setAlways(false)} />
              <span className="choice__name">Only during set hours</span>
              <span className="choice__hint">Every day, in your local time. Bookings never run into the hours you keep for yourself.</span>
            </label>
          </div>
          {!always && (
            <div className="row">
              <label className="field">
                <span className="field__label">From</span>
                <input type="time" step={900} value={from} onChange={(e) => setFrom(e.target.value)} required />
              </label>
              <label className="field">
                <span className="field__label">To</span>
                <input type="time" step={900} value={to} onChange={(e) => setTo(e.target.value)} required />
                <span className="field__hint">{fromHHMM(to) <= fromHHMM(from) ? "Ends the next morning." : "Same day."}</span>
              </label>
            </div>
          )}
        </fieldset>
        <fieldset className="group">
          <legend className="group__title">Who may use it</legend>
          <div className="choice choice--inline">
            <label className={cx("choice__opt", !deptOnly && "choice__opt--on")}>
              <input type="radio" name={`who-${node.id}`} checked={!deptOnly} onChange={() => setDeptOnly(false)} />
              <span className="choice__name">Everyone at the university</span>
              <span className="choice__hint">More bookings, so you earn more.</span>
            </label>
            <label className={cx("choice__opt", deptOnly && "choice__opt--on", !info.department && "choice__opt--off")}>
              <input type="radio" name={`who-${node.id}`} checked={deptOnly} disabled={!info.department} onChange={() => setDeptOnly(true)} />
              <span className="choice__name">Only {info.department ? info.department.name : "my department"}</span>
              <span className="choice__hint">{info.department ? "Other departments cannot book it." : "Choose your department on the Credits page first."}</span>
            </label>
          </div>
        </fieldset>
        <div className="row">
          <label className="field">
            <span className="field__label">Name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required />
          </label>
          <div className="field">
            <span className="field__label">Price</span>
            <p className="field__value">{node.rate} credits per GPU-hour</p>
            <span className="field__hint">
              Set by the university for this GPU model. You earn {info.owner_share_pct}% of what people pay, about{" "}
              {Math.floor((node.rate * info.owner_share_pct) / 100)} credits for every hour your GPU is booked.
            </span>
          </div>
        </div>
        {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
        <button className="btn btn--primary" disabled={busy}>{busy ? "Saving" : "Save changes"}</button>
      </form>
    </div>
  );
}

export default function Share() {
  const info = usePoll(() => api.get<ShareInfo>("/api/share/info"), 0);
  const mine = usePoll(() => api.get<SharedNode[]>("/api/share/nodes"), 5000);
  const [label, setLabel] = useState("");
  const [installMl, setInstallMl] = useState(true);
  const [noAdmin, setNoAdmin] = useState(false);
  const [made, setMade] = useState<CodeInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  const make = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      setMade(await api.post<CodeInfo>("/api/share/codes", { label, install_ml: installMl, no_admin: noAdmin }));
    } catch (err) {
      setError(errorText(err));
    }
  };

  const i = info.data;
  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">Share a GPU</h1>
          <p className="page__lead">
            Add a Windows computer with an NVIDIA GPU. While you are not using it, other people book its GPU from this website
            {i ? ` and you earn ${i.owner_share_pct}% of what they pay` : ""}. You decide when it is shared, and you can pause it at any time.
          </p>
        </div>
      </div>

      {i && !i.can_share && <Notice kind="warn">Sharing your own computer is not enabled for your account. Ask a lab admin.</Notice>}
      {i?.can_share && (
        <section className="section enroll">
          <h2 className="section__title">Add a computer</h2>
          <p className="small">Make a setup link, then open it on the computer you want to share. It takes one click there; the setup does the rest.</p>
          <form className="row row--end" onSubmit={make}>
            <label className="field">
              <span className="field__label">Name for the computer</span>
              <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="For example: My gaming laptop" maxLength={80} />
            </label>
            <label className="check">
              <input type="checkbox" checked={installMl} onChange={(e) => setInstallMl(e.target.checked)} />
              <span>Also install PyTorch and JupyterLab (about 3 GB)</span>
            </label>
            <label className="check">
              <input type="checkbox" checked={noAdmin} onChange={(e) => setNoAdmin(e.target.checked)} />
              <span>I have no administrator rights there</span>
            </label>
            <button className="btn btn--primary">Make setup link</button>
          </form>
          {error && <Notice kind="error">{error}</Notice>}
          {made && <SetupLinkPanel made={made} statusUrl={`/api/share/codes/${made.code}`} />}
        </section>
      )}

      <section className="section">
        <h2 className="section__title">Your computers</h2>
        {mine.error && <Notice kind="error">{mine.error}</Notice>}
        {mine.data && mine.data.length === 0 && <p className="muted">You are not sharing a computer yet.</p>}
        {i && mine.data?.map((n) => <SharedPc key={n.id} node={n} info={i} onSaved={mine.reload} />)}
      </section>
    </div>
  );
}
