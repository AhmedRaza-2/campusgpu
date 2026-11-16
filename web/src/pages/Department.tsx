import { FormEvent, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, DeptMember, DeptPage, errorText } from "../api";
import { useAuth } from "../App";
import { Empty, Notice } from "../components";
import { credits, fmtAgo, fmtWhen, usePoll } from "../util";
import { RequestReview } from "./Requests";

const HISTORY_LABEL: Record<string, string> = {
  allocate: "Budget added",
  grant: "Given to",
  adjust: "Budget taken back",
};

/** Fair share as one sentence a manager can act on. */
export function FairShareLine({ f }: { f: DeptPage["fairshare"] }) {
  if (f.factor === undefined) return null;
  const used = f.usage_pct ?? 0;
  const share = f.share_pct ?? 0;
  const verdict = used < share * 0.8 ? "less than its share, so its jobs go first when the pool is full"
    : used > share * 1.2 ? "more than its share, so others go first when the pool is full"
    : "about its share";
  return (
    <p className="small">
      Recent GPU use: <strong>{used}%</strong> of the pool against a share of <strong>{share}%</strong>, {verdict}.
      Queue priority bonus now: {f.bonus} points.
    </p>
  );
}

function GiveOne({ deptId, m, onDone }: { deptId: number; m: DeptMember; onDone: (msg: string, ok: boolean) => void }) {
  const give = async () => {
    const raw = window.prompt(`Give ${m.name || m.email} credits from the department budget:`, "100");
    if (!raw) return;
    const amount = Number(raw);
    if (!Number.isInteger(amount) || amount <= 0) return onDone("Enter a whole number above zero.", false);
    try {
      await api.post(`/api/departments/${deptId}/grant`, { user_id: m.id, amount });
      onDone(`Gave ${credits(amount)} to ${m.name || m.email}.`, true);
    } catch (e) {
      onDone(errorText(e), false);
    }
  };
  return <button type="button" className="btn btn--ghost btn--small" onClick={give}>Give credits</button>;
}

export default function Department() {
  const { me } = useAuth();
  const { id } = useParams();
  const deptId = id ? Number(id) : me.department?.id;
  const page = usePoll(() => api.get<DeptPage>(`/api/departments/${deptId}`), 20000, [deptId]);
  const [msg, setMsg] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [each, setEach] = useState(100);
  const [note, setNote] = useState("");

  if (!deptId) return <div className="page"><Empty title="You are not in a department." /></div>;
  const d = page.data;
  const done = (text: string, ok: boolean) => {
    setMsg({ kind: ok ? "success" : "error", text });
    page.reload();
  };

  const giveAll = async (e: FormEvent) => {
    e.preventDefault();
    if (!d) return;
    const total = each * d.members.length;
    if (!window.confirm(`Give ${credits(each)} to each of the ${d.members.length} members (${credits(total)} from the budget)?`)) return;
    try {
      await api.post(`/api/departments/${deptId}/grant-all`, { amount: each, note });
      done(`Gave ${credits(each)} to each of ${d.members.length} members.`, true);
    } catch (err) {
      done(errorText(err), false);
    }
  };

  const remove = async (m: DeptMember) => {
    if (!window.confirm(`Remove ${m.name || m.email} from the department? Their credits stay theirs.`)) return;
    try {
      await api.post(`/api/departments/${deptId}/members/${m.id}/remove`);
      done(`Removed ${m.name || m.email}.`, true);
    } catch (e) {
      done(errorText(e), false);
    }
  };

  return (
    <div className="page">
      {me.role === "admin" && <p className="crumbs"><Link to="/admin?tab=departments">Departments</Link></p>}
      <div className="page__head">
        <div>
          <h1 className="page__title">{d?.department.name ?? "Department"}</h1>
          <p className="page__lead">
            Hand out the department's credits, answer requests, and see who uses the GPUs. Credits you give come from the
            department budget; ask the admins on the Credits page when it runs low.
          </p>
        </div>
      </div>
      {page.error && <Notice kind="error">{page.error}</Notice>}
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      {d && (
        <>
          <dl className="readout">
            <div><dt>Budget to hand out</dt><dd>{credits(d.department.budget)}</dd></div>
            <div><dt>Members</dt><dd>{d.totals.members}</dd></div>
            <div><dt>GPU-hours, 30 days</dt><dd>{d.totals.gpu_hours_30d}</dd></div>
            <div><dt>Credits spent, 30 days</dt><dd>{d.totals.spent_30d}</dd></div>
            <div><dt>Given out, 30 days</dt><dd>{d.totals.granted_30d}</dd></div>
            <div><dt>Requests waiting</dt><dd>{d.totals.pending_requests}</dd></div>
          </dl>
          <FairShareLine f={d.fairshare} />

          <section className="section">
            <h2 className="section__title">Requests</h2>
            <RequestReview budget={d.department.budget} onChange={page.reload} />
          </section>

          <section className="section">
            <h2 className="section__title">Give every member credits</h2>
            <form className="row row--end" onSubmit={giveAll}>
              <label className="field">
                <span className="field__label">Credits each</span>
                <input className="input--small" type="number" min={1} value={each} onChange={(e) => setEach(Number(e.target.value))} />
              </label>
              <label className="field">
                <span className="field__label">What for (they see this)</span>
                <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="For example: Deep Learning, lab 4" maxLength={200} />
              </label>
              <button className="btn btn--primary">Give {credits(each * d.members.length)} in total</button>
            </form>
            <p className="small muted">Everyone gets it or nobody does: if the budget is too small, nothing is given.</p>
          </section>

          <section className="section">
            <h2 className="section__title">Members</h2>
            {d.members.length === 0 && <Empty title="Nobody has joined yet." >People choose their department after they sign in.</Empty>}
            {d.members.length > 0 && (
              <div className="tablewrap">
                <table className="table">
                  <thead><tr><th>Person</th><th className="num">Balance</th><th className="num">GPU-hours, 30 days</th><th className="num">Spent, 30 days</th><th>Last seen</th><th /></tr></thead>
                  <tbody>
                    {d.members.map((m) => (
                      <tr key={m.id}>
                        <td>{m.name}{m.is_manager && <span className="chip chip--booked chip--inline">Manager</span>}<span className="table__sub">{m.email}, {m.role}</span></td>
                        <td className="num">{m.balance}</td>
                        <td className="num">{m.gpu_hours}<span className="table__sub">{m.sessions} sessions</span></td>
                        <td className="num">{m.spent}</td>
                        <td>{fmtAgo(m.last_login_at)}</td>
                        <td className="num">
                          <GiveOne deptId={deptId} m={m} onDone={done} />
                          {m.id !== me.id && <button type="button" className="btn btn--ghost btn--small" onClick={() => remove(m)}>Remove</button>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {d.pcs.length > 0 && (
            <section className="section">
              <h2 className="section__title">Computers only for this department</h2>
              <ul className="plain">
                {d.pcs.map((n) => (
                  <li key={n.id}>
                    <strong>{n.name}</strong> ({n.status}), {n.gpus.join(", ") || "no GPU reported"}, {n.rate} credits per GPU-hour
                    {n.owner_name ? `, shared by ${n.owner_name}` : ""}
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="section">
            <h2 className="section__title">Budget history</h2>
            {d.history.length === 0 && <Empty title="No budget movements yet." />}
            {d.history.length > 0 && (
              <div className="tablewrap">
                <table className="table">
                  <thead><tr><th>When</th><th>What</th><th className="num">Amount</th><th className="num">Budget after</th></tr></thead>
                  <tbody>
                    {d.history.map((e) => (
                      <tr key={e.id}>
                        <td>{fmtWhen(e.created_at)}</td>
                        <td>
                          {HISTORY_LABEL[e.kind] ?? e.kind}{e.kind === "grant" && e.who ? ` ${e.who}` : e.kind === "grant" ? " members" : ""}
                          <span className="table__sub">{e.note}{e.by ? ` (by ${e.by})` : ""}</span>
                        </td>
                        <td className={e.amount > 0 ? "num plus" : "num minus"}>{e.amount > 0 ? `+${e.amount}` : e.amount}</td>
                        <td className="num">{e.balance_after}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
