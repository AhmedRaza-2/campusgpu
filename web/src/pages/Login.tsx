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
  const [password, setPassword] = useState("");
  const [key, setKey] = useState(() => new URLSearchParams(window.location.search).get("key") ?? "");
  // A link with ?key= is an invitation: open the "new account" form straight away.
  const [isNew, setIsNew] = useState(() => new URLSearchParams(window.location.search).has("key"));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get<AuthConfig>("/api/auth/config").then(setCfg).catch((e) => setError(errorText(e)));
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (cfg?.password_login) {
        await api.post("/api/auth/password-login", { email, password, name, key: isNew ? key : "" });
      } else {
        await api.post("/api/auth/dev-login", { email, name, role: role || undefined, key });
      }
      window.history.replaceState(null, "", window.location.pathname);
      await onSignedIn();
    } catch (err) {
      const text = errorText(err);
      setError(text);
      if (/invite key/i.test(text)) setIsNew(true);  // the server says this address needs the invite key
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
        <h1 className="login__title">Use a GPU from your browser, or share yours.</h1>
        <p className="login__lead">
          Lab PCs and members' computers pool their GPUs here. Book one by the hour and open JupyterLab or
          run a script on it. Not using your own GPU? Share it and earn credits while it works for someone else.
        </p>

        <div className="login__actions">
          {error && <Notice kind="error">{error}</Notice>}
          {cfg?.google && (
            <a className="btn btn--primary btn--large" href={`/api/auth/google/login?next=${encodeURIComponent(window.location.pathname)}`}>
              Continue with your university Google account
            </a>
          )}
          {cfg && !cfg.google && !cfg.dev_login && !cfg.password_login && (
            <Notice kind="warn">Sign-in is not set up on this server yet. Ask a lab admin to configure Google sign-in.</Notice>
          )}

          {cfg?.password_login && (
            <form className="devlogin" onSubmit={submit}>
              <div className="tabs tabs--small" role="tablist" aria-label="Sign in or create an account">
                <button type="button" role="tab" aria-selected={!isNew} className={cx("tab", !isNew && "tab--on")} onClick={() => setIsNew(false)}>Sign in</button>
                <button type="button" role="tab" aria-selected={isNew} className={cx("tab", isNew && "tab--on")} onClick={() => setIsNew(true)}>New here</button>
              </div>
              <label className="field">
                <span className="field__label">Email</span>
                <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" autoComplete="email" />
              </label>
              <label className="field">
                <span className="field__label">{isNew ? "Choose a password" : "Password"}</span>
                <input type="password" required minLength={isNew ? 8 : undefined} value={password} onChange={(e) => setPassword(e.target.value)}
                  autoComplete={isNew ? "new-password" : "current-password"} />
                {isNew && <span className="field__hint">At least 8 characters.</span>}
              </label>
              {isNew && (
                <>
                  {cfg.invite_key_required && (
                    <label className="field">
                      <span className="field__label">Invite key</span>
                      <input required value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" spellCheck={false} />
                      <span className="field__hint">From the person who invited you. An invitation link fills it in for you.</span>
                    </label>
                  )}
                  <label className="field">
                    <span className="field__label">Your name</span>
                    <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Optional" autoComplete="name" />
                  </label>
                </>
              )}
              <button className="btn btn--primary" disabled={busy}>{busy ? "Signing in" : isNew ? "Create my account" : "Sign in"}</button>
              {!isNew && <p className="muted small">Forgot your password? Ask a lab admin to reset it.</p>}
            </form>
          )}

          {cfg?.dev_login && (
            <form className="devlogin" onSubmit={submit}>
              <h2 className="devlogin__title">Test sign-in</h2>
              <p className="muted">
                {cfg.allow_all ? "Any email address works while the server is in test mode." : "For testing only."}
                {" "}A lab admin turns this off before going live.
              </p>
              <label className="field">
                <span className="field__label">{cfg.allow_all ? "Email" : "University email"}</span>
                <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder={cfg.allow_all ? "you@example.com" : "name@university.edu"} autoComplete="email" />
              </label>
              {cfg.dev_login_key_required && (
                <label className="field">
                  <span className="field__label">Test key</span>
                  <input required value={key} onChange={(e) => setKey(e.target.value)} placeholder="Shown in the server window" autoComplete="off" spellCheck={false} />
                  <span className="field__hint">The server prints it when it starts. The link it shows has the key filled in already.</span>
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
              ? "No computers are sharing a GPU yet."
              : `${s.gpus_free} of ${s.gpus_total} GPUs are free on ${s.nodes_online} computer${s.nodes_online === 1 ? "" : "s"}.`}
            {s.queue_length > 0 && ` ${s.queue_length} request${s.queue_length === 1 ? " is" : "s are"} waiting.`}
          </p>
        ) : (
          <p className="login__livetext">{status.error ? "The server is not reachable." : "Checking the pool"}</p>
        )}
        <div className="login__ways">
          <section>
            <h3 className="login__waytitle">Use a GPU</h3>
            <ol className="login__steps">
              <li>Sign in. New accounts start with free credits.</li>
              <li>Press <strong>Open JupyterLab</strong>, or upload a Python script.</li>
              <li>It runs on a free GPU. Unused time is refunded.</li>
            </ol>
          </section>
          <section>
            <h3 className="login__waytitle">Share your GPU</h3>
            <ol className="login__steps">
              <li>Sign in and open <strong>Share a GPU</strong>.</li>
              <li>Run the small setup file on the computer with the GPU.</li>
              <li>Choose when it is shared. You earn credits when people use it.</li>
            </ol>
          </section>
        </div>
      </aside>
    </div>
  );
}
