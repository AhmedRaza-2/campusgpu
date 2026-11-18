import { createContext, FormEvent, useContext, useEffect, useState } from "react";
import { BrowserRouter, Link, NavLink, Navigate, Outlet, Route, Routes } from "react-router-dom";
import { api, ClusterOverview, DeptBrief, errorText, Me } from "./api";
import { Notice, PoolStrip } from "./components";
import { credits, usePoll } from "./util";
import Department from "./pages/Department";
import Login from "./pages/Login";
import Pool from "./pages/Pool";
import Book from "./pages/Book";
import { RunGroupPage, SessionDetail, Sessions } from "./pages/Sessions";
import { Pay, Wallet } from "./pages/Wallet";
import Admin from "./pages/Admin";
import Share from "./pages/Share";

interface AuthState {
  me: Me;
  refresh: () => Promise<void>;
}

const AuthCtx = createContext<AuthState | null>(null);
const ClusterCtx = createContext<{ overview: ClusterOverview | null; error: string | null; reload: () => void }>({
  overview: null,
  error: null,
  reload: () => undefined,
});

export function useAuth(): AuthState {
  const value = useContext(AuthCtx);
  if (!value) throw new Error("useAuth outside provider");
  return value;
}

export const useCluster = () => useContext(ClusterCtx);

export default function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const refresh = async () => {
    try {
      setMe(await api.get<Me>("/api/me"));
    } catch {
      setMe(null);
    }
  };
  useEffect(() => {
    refresh();
  }, []);

  if (me === undefined) return <div className="boot">Connecting to CampusGPU</div>;
  if (me === null) return <Login onSignedIn={refresh} />;

  return (
    <AuthCtx.Provider value={{ me, refresh }}>
      <BrowserRouter>
        <Routes>
          <Route path="/pay/:id" element={<Pay />} />
          <Route element={<Shell />}>
            <Route index element={<Pool />} />
            <Route path="book" element={<Book />} />
            <Route path="sessions" element={<Sessions />} />
            <Route path="sessions/:id" element={<SessionDetail />} />
            <Route path="credits" element={<Wallet />} />
            <Route path="share" element={<Share />} />
            <Route path="runs/:gid" element={<RunGroupPage />} />
            {(me.is_manager || me.role === "admin") && <Route path="department/:id?" element={<Department />} />}
            {me.role === "admin" && <Route path="admin" element={<Admin />} />}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthCtx.Provider>
  );
}

function Shell() {
  const { me, refresh } = useAuth();
  const cluster = usePoll(() => api.get<ClusterOverview>("/api/cluster/overview"), 5000);
  const reviewer = me.is_manager || me.role === "admin";
  const waiting = usePoll(() => (reviewer ? api.get<{ pending: number; access: number }>("/api/credits/review/count") : Promise.resolve({ pending: 0, access: 0 })), 30000, [reviewer]);
  const pending = waiting.data?.pending ?? 0;
  const adminWaiting = pending + (waiting.data?.access ?? 0);  // credit requests + people asking for access
  useEffect(() => {
    const t = window.setInterval(refresh, 30000);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const signOut = async () => {
    await api.post("/api/auth/logout");
    await refresh();
  };

  return (
    <ClusterCtx.Provider value={{ overview: cluster.data, error: cluster.error, reload: cluster.reload }}>
      <a className="skip" href="#main">Skip to content</a>
      <header className="top">
        <div className="top__inner">
          <Link to="/" className="brand" aria-label="CampusGPU home">
            <span className="brand__mark" aria-hidden="true"><i /><i /><i /><i /></span>
            CampusGPU
          </Link>
          <nav className="nav" aria-label="Main">
            <NavLink to="/" end>GPU pool</NavLink>
            <NavLink to="/book">Book</NavLink>
            <NavLink to="/sessions">My sessions</NavLink>
            <NavLink to="/credits">Credits</NavLink>
            <NavLink to="/share">Share a GPU</NavLink>
            {me.is_manager && (
              <NavLink to="/department">
                Department{pending > 0 && me.role !== "admin" && <span className="badge" aria-label={`${pending} requests waiting`}>{pending}</span>}
              </NavLink>
            )}
            {me.role === "admin" && (
              <NavLink to="/admin">
                Admin{adminWaiting > 0 && <span className="badge" aria-label={`${adminWaiting} requests waiting`}>{adminWaiting}</span>}
              </NavLink>
            )}
          </nav>
          <div className="account">
            <Link to="/credits" className="account__balance" title="Your credit balance">{credits(me.balance)}</Link>
            <span className="account__name" title={me.email}>{me.name || me.email}</span>
            <button type="button" className="btn btn--ghost btn--small" onClick={signOut}>Sign out</button>
          </div>
        </div>
        <div className="top__strip">
          {cluster.data ? <PoolStrip nodes={cluster.data.nodes} queue={cluster.data.queue_length} /> : <span className="strip__text">Reading the GPU pool</span>}
          {cluster.error && <span className="strip__error">Connection problem: {cluster.error}</span>}
        </div>
      </header>
      {me.status !== "active" && (
        <div className="banner" role="status">
          Your account is waiting for a lab admin to approve it. You can look around, but booking is off until then.
        </div>
      )}
      {me.status === "active" && !me.department && me.role !== "admin" && <OnboardingBanner />}
      <main id="main" className="main">
        <Outlet />
      </main>
    </ClusterCtx.Provider>
  );
}

/** First sign-in: which department are you in? (Only shown when the university has departments.) */
export function ChooseDepartment({ compact = false }: { compact?: boolean }) {
  const { refresh } = useAuth();
  const [depts, setDepts] = useState<DeptBrief[] | null>(null);
  const [choice, setChoice] = useState("");
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.get<DeptBrief[]>("/api/departments").then(setDepts).catch(() => setDepts([]));
  }, []);
  if (!depts || depts.length === 0) return null;
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!choice) return;
    setError(null);
    try {
      await api.patch("/api/me", { department_id: Number(choice) });
      await refresh();
    } catch (err) {
      setError(errorText(err));
    }
  };
  return (
    <form className={compact ? "onboard__form" : "choose"} onSubmit={save}>
      {!compact && <h2 className="section__title">Your department</h2>}
      <label className="field">
        <span className="field__label">{compact ? "Which department are you in?" : "Choose it once; an admin can move you later"}</span>
        <select value={choice} onChange={(e) => setChoice(e.target.value)} required>
          <option value="">Choose your department</option>
          {depts.map((d) => <option key={d.id} value={d.id}>{d.name}{d.code ? ` (${d.code})` : ""}</option>)}
        </select>
      </label>
      <button className="btn btn--primary">Save</button>
      {error && <Notice kind="error">{error}</Notice>}
    </form>
  );
}

function OnboardingBanner() {
  const [hidden, setHidden] = useState(false);
  const [any, setAny] = useState(false);
  useEffect(() => {
    api.get<DeptBrief[]>("/api/departments").then((d) => setAny(d.length > 0)).catch(() => setAny(false));
  }, []);
  if (hidden || !any) return null;
  return (
    <div className="onboard" role="region" aria-label="Choose your department">
      <div className="onboard__inner">
        <p className="onboard__text">
          Tell us your department. Its manager can give you credits, and some lab PCs are only for their department.
        </p>
        <ChooseDepartment compact />
        <button type="button" className="btn btn--ghost btn--small" onClick={() => setHidden(true)}>Later</button>
      </div>
    </div>
  );
}
