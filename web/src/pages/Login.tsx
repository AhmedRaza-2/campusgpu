import { FormEvent, useEffect, useState } from "react";
import { api, AuthConfig, errorText, PublicStatus } from "../api";
import { Notice } from "../components";
import { cx, usePoll } from "../util";

export default function Login({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [cfg, setCfg] = useState<AuthConfig | null>(null);
  const status = usePoll(() => api.get<PublicStatus>("/api/public/status"), 10000);
  const [error, setError] = useState<string | null>(() => new URLSearchParams(window.location.search).get("login_error"));
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get<AuthConfig>("/api/auth/config").then(setCfg).catch((e) => setError(errorText(e)));
  }, []);

  const devLogin = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/auth/dev-login", { email, name, role: role || undefined });
      window.history.replaceState(null, "", window.location.pathname);
      await onSignedIn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const s = status.data;
  const leds = s ? [
    ...Array(s.gpus_free).fill("free"),
    ...Array(s.gpus_busy).fill("busy"),
    ...Array(Math.max(0, s.gpus_total - s.gpus_free - s.gpus_busy)).fill("off"),
  ] : [];

  return (
    <div className="login">
      <div className="login__intro">
        <p className="brand brand--large">
          <span className="brand__mark" aria-hidden="true"><i /><i /><i /><i /></span>
          CampusGPU
        </p>
        <h1 className="login__title">Train your models on the lab GPUs, from your office or from home.</h1>
        <p className="login__lead">
          The GPUs in the university computer labs sit idle most of the day. They are pooled into one cluster:
          choose how many you need and for how long, and your job runs on a free lab PC.
        </p>

        <div className="login__actions">
          {error && <Notice kind="error">{error}</Notice>}
          {cfg?.google && (
            <a className="btn btn--primary btn--large" href={`/api/auth/google/login?next=${encodeURIComponent(window.location.pathname)}`}>
              Continue with your university Google account
            </a>
          )}
          {cfg && !cfg.google && !cfg.dev_login && (
            <Notice kind="warn">Sign-in is not set up on this server yet. Ask a lab admin to configure Google sign-in.</Notice>
          )}
          {cfg?.dev_login && (
            <form className="devlogin" onSubmit={devLogin}>
              <h2 className="devlogin__title">Demo sign-in</h2>
              <p className="muted">For testing only. A lab admin turns this off before going live.</p>
              <label className="field">
                <span className="field__label">University email</span>
                <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@university.edu" autoComplete="email" />
              </label>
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
              <button className="btn btn--primary" disabled={busy}>{busy ? "Signing in" : "Sign in"}</button>
            </form>
          )}
        </div>
      </div>

      <aside className="login__live" aria-live="polite">
        <h2 className="login__livetitle">The pool right now</h2>
        <div className="login__leds" aria-hidden="true">
          {leds.map((kind, i) => <span key={i} className={cx("led", "led--big", `led--${kind}`)} />)}
        </div>
        {s ? (
          <p className="login__livetext">
            {s.gpus_total === 0
              ? "No lab PCs are connected yet."
              : `${s.gpus_free} of ${s.gpus_total} GPUs are free on ${s.nodes_online} lab PC${s.nodes_online === 1 ? "" : "s"}.`}
            {s.queue_length > 0 && ` ${s.queue_length} request${s.queue_length === 1 ? " is" : "s are"} waiting.`}
          </p>
        ) : (
          <p className="login__livetext">{status.error ? "The server is not reachable." : "Checking the labs"}</p>
        )}
        <ul className="login__facts">
          <li>Run a Python script or open JupyterLab in your browser.</li>
          <li>Pay with credits. Unused time is refunded in 15-minute blocks.</li>
          <li>Every university account starts with free credits.</li>
        </ul>
      </aside>
    </div>
  );
}
