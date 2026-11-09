import { Link, useNavigate } from "react-router-dom";
import { api, Booking, Gpu, NodeInfo } from "../api";
import { useAuth, useCluster } from "../App";
import { Chassis, Empty, Notice, StatusChip } from "../components";
import { fmtIn, fmtTime, fmtWhen, usePoll } from "../util";

export default function Pool() {
  const { me } = useAuth();
  const { overview, error } = useCluster();
  const navigate = useNavigate();
  const mine = usePoll(() => api.get<Booking[]>("/api/bookings?scope=open"), 5000);

  const pick = (g: Gpu) => navigate(`/book?node=${g.node_id}`);

  if (!overview) return error ? <Notice kind="error">{error}</Notice> : <p className="muted">Reading the GPU pool</p>;

  const labs = new Map<string, NodeInfo[]>();
  for (const n of overview.nodes) {
    const key = n.lab || "Other lab PCs";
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
            {mine.data.map((b) => (
              <li key={b.id}>
                <Link to={`/sessions/${b.id}`} className="mine__item">
                  <StatusChip status={b.status} />
                  <span className="mine__title">{b.title}</span>
                  <span className="mine__when">
                    {b.status === "queued"
                      ? b.eta_at ? `expected ${fmtIn(b.eta_at)}` : "waiting for a matching GPU"
                      : b.status === "scheduled"
                        ? `starts ${fmtWhen(b.start_at)}`
                        : `until ${fmtTime(b.end_at)}`}
                    {b.node ? ` on ${b.node.name}` : ""}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {overview.nodes.length === 0 ? (
        <Empty title="No lab PCs are connected yet.">
          {me.role === "admin" ? (
            <p>Install the agent on a lab PC to add its GPUs. <Link to="/admin?tab=nodes">Add a lab PC</Link></p>
          ) : (
            <p>When a lab admin connects the lab PCs, their GPUs appear here.</p>
          )}
        </Empty>
      ) : (
        [...labs.entries()].map(([lab, nodes]) => (
          <section key={lab} className="lab" aria-label={lab}>
            <h2 className="section__title">{lab}</h2>
            <div className="lab__grid">
              {nodes.map((n) => <Chassis key={n.id} node={n} onPick={me.status === "active" ? pick : undefined} />)}
            </div>
          </section>
        ))
      )}
      <p className="muted small">Select a free GPU to book it on that lab PC. Updated every few seconds.</p>
    </div>
  );
}
