import { FormEvent, useEffect, useState } from "react";
import { api, AuthConfig, DeptBrief, errorText, PublicStatus } from "../api";
import { Notice } from "../components";
import { cx, usePoll } from "../util";
import "../landing.css";

/* ---------------------------------------------------------------------------------------------
   The signed-out page: what CampusGPU is, and the way in (sign in, or ask for access).
   Colour follows 60-30-10: lab grey page (60), circuit-board green hero and panels (30),
   signal amber for the actions and the lit GPUs (10).
--------------------------------------------------------------------------------------------- */

/** The 3D picture: a scheduler in the middle hands jobs to the GPUs of four computers. */
const NODES = [
  { x: 36, y: 36, leds: 4 },
  { x: 394, y: 36, leds: 2 },
  { x: 36, y: 394, leds: 2 },
  { x: 394, y: 394, leds: 4 },
];

function ClusterScene({ paused }: { paused: boolean }) {
  return (
    <div className={cx("scene", paused && "scene--paused")} aria-hidden="true">
      <div className="scene__scale">
        <div className="board">
          <div className="board__grid" />
          {NODES.map((n, i) => (
            <span key={`t${i}`} className={`trace trace--${i}`} />
          ))}
          {NODES.map((n, i) => (
            <span key={`p${i}`} className={`packet packet--${i}`} />
          ))}
          <div className="box box--server" style={{ left: 205, top: 205 }}>
            <div className="box__top">
              <span className="server__mark"><i /><i /><i /><i /></span>
            </div>
            <div className="box__front" />
            <div className="box__side" />
          </div>
          {NODES.map((n, i) => (
            <div key={i} className="box box--node" style={{ left: n.x, top: n.y }}>
              <div className="box__top">
                <span className={cx("gpus", n.leds === 2 && "gpus--two")}>
                  {Array.from({ length: n.leds }, (_, j) => (
                    <i key={j} className={cx("gpu", j === 0 && `gpu--job gpu--job-${i}`)} />
                  ))}
                </span>
              </div>
              <div className="box__front" />
              <div className="box__side" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function LiveLine({ s, error }: { s: PublicStatus | null; error: string | null }) {
  if (!s) return <p className="lp-live">{error ? "The server is not reachable right now. Try again in a minute." : "Checking the pool…"}</p>;
  if (s.gpus_total === 0) return <p className="lp-live">No computers are sharing a GPU yet.</p>;
  return (
    <p className="lp-live">
      <span className="lp-live__leds" aria-hidden="true">
        {Array.from({ length: Math.min(s.gpus_total, 24) }, (_, i) => (
          <i key={i} className={i < s.gpus_free ? "on" : i < s.gpus_free + s.gpus_busy ? "busy" : ""} />
        ))}
      </span>
      <span>
        <strong>{s.gpus_free} of {s.gpus_total} GPUs</strong> are free right now on {s.nodes_online} computer{s.nodes_online === 1 ? "" : "s"}
        {s.queue_length > 0 ? `, ${s.queue_length} request${s.queue_length === 1 ? "" : "s"} waiting` : ""}.
      </span>
    </p>
  );
}

/* ---------- the way in ------------------------------------------------------------------------ */
function AccessPanel({ cfg, onSignedIn, mode, setMode }: {
  cfg: AuthConfig; onSignedIn: () => Promise<void>; mode: "signin" | "request"; setMode: (m: "signin" | "request") => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [dept, setDept] = useState("");
  const [note, setNote] = useState("");
  const [role, setRole] = useState("");
  const [key, setKey] = useState(() => new URLSearchParams(window.location.search).get("key") ?? "");
  const [depts, setDepts] = useState<DeptBrief[]>([]);
  const [error, setError] = useState<string | null>(() => new URLSearchParams(window.location.search).get("login_error"));
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (cfg.access_requests) api.get<DeptBrief[]>("/api/public/departments").then(setDepts).catch(() => setDepts([]));
  }, [cfg.access_requests]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (cfg.password_login && mode === "request") {
        const r = await api.post<{ status: string }>("/api/auth/request-access", {
          email, password, name, note, department_id: dept ? Number(dept) : null,
        });
        if (r.status === "active") {
          window.history.replaceState(null, "", window.location.pathname);
          await onSignedIn();
        } else {
          setSent(true);
        }
        return;
      }
      if (cfg.password_login) await api.post("/api/auth/password-login", { email, password });
      else await api.post("/api/auth/dev-login", { email, name, role: role || undefined, key });
      window.history.replaceState(null, "", window.location.pathname);
      await onSignedIn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="lp-card">
      {cfg.google && (
        <a className="btn btn--primary btn--large btn--block" href={`/api/auth/google/login?next=${encodeURIComponent(window.location.pathname)}`}>
          Continue with your university Google account
        </a>
      )}
      {!cfg.google && !cfg.dev_login && !cfg.password_login && (
        <Notice kind="warn">Sign-in is not set up on this server yet. Ask a lab admin to configure it.</Notice>
      )}

      {cfg.password_login && (
        <>
          <div className="tabs tabs--small" role="tablist" aria-label="Sign in or ask for access">
            <button type="button" role="tab" aria-selected={mode === "signin"} className={cx("tab", mode === "signin" && "tab--on")}
              onClick={() => { setMode("signin"); setError(null); }}>Sign in</button>
            <button type="button" role="tab" aria-selected={mode === "request"} className={cx("tab", mode === "request" && "tab--on")}
              onClick={() => { setMode("request"); setError(null); }}>Request access</button>
          </div>
          {sent ? (
            <div className="lp-sent" role="status">
              <p className="lp-sent__title">Request sent</p>
              <p>A lab admin will look at it. Once it is approved, sign in here with <strong>{email}</strong> and the password you chose. You start with free credits.</p>
              <button type="button" className="btn" onClick={() => { setSent(false); setMode("signin"); }}>Back to sign in</button>
            </div>
          ) : (
            <form className="lp-form" onSubmit={submit}>
              {mode === "request" && (
                <label className="field">
                  <span className="field__label">Full name</span>
                  <input name="name" required value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" maxLength={120} />
                </label>
              )}
              <label className="field">
                <span className="field__label">Email</span>
                <input name="email" type="email" required spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="you@university.edu" />
              </label>
              <label className="field">
                <span className="field__label">{mode === "request" ? "Choose a password" : "Password"}</span>
                <input name="password" type="password" required minLength={mode === "request" ? 8 : undefined} value={password}
                  onChange={(e) => setPassword(e.target.value)} autoComplete={mode === "request" ? "new-password" : "current-password"} />
                {mode === "request" && <span className="field__hint">At least 8 characters. You sign in with it once you are approved.</span>}
              </label>
              {mode === "request" && depts.length > 0 && (
                <label className="field">
                  <span className="field__label">Department</span>
                  <select name="department" value={dept} onChange={(e) => setDept(e.target.value)}>
                    <option value="">Not in a department</option>
                    {depts.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                  </select>
                </label>
              )}
              {mode === "request" && (
                <label className="field">
                  <span className="field__label">What will you use it for?</span>
                  <textarea name="reason" rows={2} value={note} onChange={(e) => setNote(e.target.value)} maxLength={300}
                    placeholder="For example: final year project, training an image classifier…" />
                </label>
              )}
              {error && <Notice kind={/waiting for an admin/i.test(error) ? "info" : "error"}>{error}</Notice>}
              <button className="btn btn--primary btn--block" disabled={busy}>
                {busy ? (mode === "request" ? "Sending…" : "Signing in…") : mode === "request" ? "Send request" : "Sign in"}
              </button>
              <p className="small muted">
                {mode === "request" ? "Only people an admin approves can use the GPUs." : "Forgot your password? Ask a lab admin to reset it, then send a new request."}
              </p>
            </form>
          )}
        </>
      )}

      {cfg.dev_login && (
        <form className="lp-form" onSubmit={submit}>
          <p className="lp-card__title">Test sign-in</p>
          <p className="small muted">{cfg.allow_all ? "Any email works while the server is in test mode." : "For testing only."} An admin turns this off before going live.</p>
          <label className="field">
            <span className="field__label">Email</span>
            <input name="email" type="email" required spellCheck={false} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="name@university.edu" />
          </label>
          {cfg.dev_login_key_required && (
            <label className="field">
              <span className="field__label">Test key</span>
              <input required value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" spellCheck={false} />
              <span className="field__hint">Printed in the server window; its link fills it in.</span>
            </label>
          )}
          <label className="field">
            <span className="field__label">Your name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Optional" autoComplete="name" />
          </label>
          <label className="field">
            <span className="field__label">Try it as</span>
            <select value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="">Decided by my email address</option>
              <option value="student">Student</option>
              <option value="faculty">Faculty</option>
              <option value="admin">Lab admin</option>
              <option value="external">Outside user</option>
            </select>
          </label>
          {error && <Notice kind="error">{error}</Notice>}
          <button className="btn btn--primary btn--block" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        </form>
      )}
    </div>
  );
}

/* ---------- the page ------------------------------------------------------------------------- */
const STEPS = [
  { title: "Request access", text: "Send your name, email and department. A lab admin approves you, and you start with free credits." },
  { title: "Book a GPU", text: "Open JupyterLab in your browser or upload a Python script. It starts on the cheapest free GPU that fits." },
  { title: "Get your results", text: "Watch the output live and download the results. Time you did not use comes back to you." },
];

const ROLES = [
  { title: "Students and researchers", text: "GPU time without owning a GPU. When a project needs more, ask your department for credits in two clicks." },
  { title: "GPU owners", text: "Share your laptop or lab PC while you are not using it. You choose the hours and who may use it, and you earn credits." },
  { title: "Departments", text: "Managers hand out the department's credit budget, answer requests, and see who uses the GPUs and how much." },
];

const ENGINE = [
  { title: "Fair share", text: "When every GPU is busy, departments that used less recently go first. Nobody waits forever." },
  { title: "One GPU, one person", text: "Bookings are placed in a single transaction, so a GPU is never given to two people." },
  { title: "Survives failures", text: "If a computer drops out, its work moves to another GPU and the unused time is refunded." },
  { title: "Parallel jobs", text: "Split one job across several GPUs on several computers, or try several settings at once." },
];

export default function Login({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const [cfgError, setCfgError] = useState<string | null>(null);
  const status = usePoll(() => api.get<PublicStatus>("/api/public/status"), 15000);
  const [mode, setMode] = useState<"signin" | "request">(() => (new URLSearchParams(window.location.search).has("key") ? "request" : "signin"));
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    api.get<AuthConfig>("/api/auth/config").then(setCfg).catch((e) => setCfgError(errorText(e)));
  }, []);

  const go = (m: "signin" | "request") => {
    setMode(m);
    document.getElementById("access")?.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };
  const canRequest = cfg?.access_requests;

  return (
    <div className="lp">
      <a className="skip" href="#access">Skip to sign in</a>
      <header className="lp-top">
        <div className="lp-wrap lp-top__inner">
          <span className="brand brand--light" translate="no">
            <span className="brand__mark" aria-hidden="true"><i /><i /><i /><i /></span>
            CampusGPU
          </span>
          <nav className="lp-top__nav" aria-label="On this page">
            <a href="#how">How it works</a>
            <a href="#who">Who it is for</a>
            <a href="#engine">Under the hood</a>
          </nav>
          <div className="lp-top__cta">
            <button type="button" className="btn btn--onbrand btn--small" onClick={() => go("signin")}>Sign in</button>
            {canRequest && <button type="button" className="btn btn--primary btn--small" onClick={() => go("request")}>Request access</button>}
          </div>
        </div>
      </header>

      <section className="lp-hero">
        <div className="lp-wrap lp-hero__inner">
          <div className="lp-hero__copy">
            <h1 className="lp-hero__title">Every idle GPU on campus, one click away.</h1>
            <p className="lp-hero__lead">
              CampusGPU pools the university's lab PCs and members' own GPUs into one shared cluster. Book a GPU by the hour,
              run a notebook or a script on it, and give it back when you are done.
            </p>
            <div className="lp-hero__actions">
              {canRequest
                ? <button type="button" className="btn btn--primary btn--large" onClick={() => go("request")}>Request access</button>
                : <button type="button" className="btn btn--primary btn--large" onClick={() => go("signin")}>Sign in</button>}
              {canRequest && <button type="button" className="btn btn--onbrand btn--large" onClick={() => go("signin")}>I have an account</button>}
            </div>
            <LiveLine s={status.data} error={status.error} />
          </div>
          <div className="lp-hero__visual">
            <ClusterScene paused={paused} />
            <button type="button" className="lp-pause" onClick={() => setPaused(!paused)} aria-pressed={paused}>
              {paused ? "Play animation" : "Pause animation"}
            </button>
          </div>
        </div>
      </section>

      <main>
        <section className="lp-section" id="how" aria-labelledby="how-title">
          <div className="lp-wrap">
            <h2 className="lp-h2" id="how-title">How it works</h2>
            <ol className="lp-steps">
              {STEPS.map((s, i) => (
                <li key={s.title} className="lp-step">
                  <span className="lp-step__n" aria-hidden="true">{i + 1}</span>
                  <h3 className="lp-h3">{s.title}</h3>
                  <p>{s.text}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="lp-section lp-section--panel" id="who" aria-labelledby="who-title">
          <div className="lp-wrap lp-split">
            <h2 className="lp-h2" id="who-title">One pool, three ways to take part</h2>
            <div className="lp-roles">
              {ROLES.map((r) => (
                <div key={r.title} className="lp-role">
                  <h3 className="lp-h3">{r.title}</h3>
                  <p>{r.text}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="lp-section" id="engine" aria-labelledby="engine-title">
          <div className="lp-wrap">
            <h2 className="lp-h2" id="engine-title">Under the hood, a real cluster</h2>
            <p className="lp-sub">The parts a university needs when many people share few GPUs, built in and tested.</p>
            <dl className="lp-specs">
              {ENGINE.map((e) => (
                <div key={e.title} className="lp-spec">
                  <dt>{e.title}</dt>
                  <dd>{e.text}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        <section className="lp-access" id="access" aria-labelledby="access-title">
          <div className="lp-wrap lp-access__inner">
            <div className="lp-access__copy">
              <h2 className="lp-h2" id="access-title">{canRequest ? "Get access" : "Sign in"}</h2>
              <p>
                {canRequest
                  ? "New here? Send a request. A lab admin checks it, usually within a day, and then you can sign in. Already approved? Sign in."
                  : "Sign in to book a GPU or share your own."}
              </p>
              <LiveLine s={status.data} error={status.error} />
            </div>
            {cfgError && <Notice kind="error">{cfgError}</Notice>}
            {cfg && <AccessPanel cfg={cfg} onSignedIn={onSignedIn} mode={mode} setMode={setMode} />}
          </div>
        </section>
      </main>

      <footer className="lp-foot">
        <div className="lp-wrap lp-foot__inner">
          <span>CampusGPU, a Parallel and Distributed Computing project.</span>
          <span>Questions about access? Ask your lab admin.</span>
        </div>
      </footer>
    </div>
  );
}
