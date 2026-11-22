import { FormEvent, useState } from "react";
import { api, CreditRequest, errorText } from "../api";
import { Empty, Notice } from "../components";
import { credits, cx, fmtWhen, usePoll } from "../util";

export const REQUEST_STATUS: Record<CreditRequest["status"], string> = {
  pending: "Waiting for an answer",
  approved: "Approved",
  rejected: "Declined",
  cancelled: "Cancelled",
};

export function RequestChip({ r }: { r: CreditRequest }) {
  const tone = r.status === "approved" ? "live" : r.status === "pending" ? "waiting" : r.status === "rejected" ? "bad" : "done";
  return (
    <span className={`chip chip--${tone}`}>
      <span className="chip__mark" aria-hidden="true" />
      {r.status === "approved" && r.granted !== r.amount ? `Approved ${r.granted} of ${r.amount}` : REQUEST_STATUS[r.status]}
    </span>
  );
}

/** One request waiting for a decision: approve all, approve part, or decline with a note. */
function PendingRequest({ r, onDone, budget }: { r: CreditRequest; onDone: () => void; budget?: number }) {
  const [amount, setAmount] = useState(r.amount);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const decide = async (approve: boolean) => {
    if (!approve && !window.confirm(`Decline ${r.user.name || r.user.email}'s request for ${credits(r.amount)}?`)) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`/api/credits/requests/${r.id}/decide`, { approve, amount: approve ? amount : null, note });
      onDone();
    } catch (e) {
      setError(errorText(e));
      onDone();
    } finally {
      setBusy(false);
    }
  };

  const tooBig = budget !== undefined && r.kind === "user" && amount > budget;
  return (
    <li className="request">
      <div className="request__who">
        <strong>{r.user.name || r.user.email}</strong>
        <span className="table__sub">
          {r.user.email}, {r.user.role}{r.department ? `, ${r.department.name}` : ", no department"}. Has {credits(r.user.balance)}.
        </span>
      </div>
      <div className="request__ask">
        <span className="request__amount">{credits(r.amount)}</span>
        <span className="table__sub">{r.kind === "department" ? `for the ${r.department?.name ?? "department"} budget` : "for themselves"}, asked {fmtWhen(r.created_at)}</span>
        <p className="request__reason">{r.reason}</p>
      </div>
      <div className="request__act">
        <div className="row">
          <label className="field">
            <span className="field__label">Give</span>
            <input className="input--small" type="number" min={1} max={r.amount} value={amount}
              onChange={(e) => setAmount(Math.max(1, Math.min(r.amount, Number(e.target.value) || 1)))} />
          </label>
          <label className="field request__note">
            <span className="field__label">Note (optional)</span>
            <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} placeholder="Shown to them" />
          </label>
        </div>
        {tooBig && <p className="small facts__neg">More than the department budget ({credits(budget!)}).</p>}
        {error && <Notice kind="error">{error}</Notice>}
        <div className="actions">
          <button type="button" className="btn btn--primary btn--small" disabled={busy || tooBig} onClick={() => decide(true)}>
            {amount === r.amount ? "Approve" : `Approve ${amount}`}
          </button>
          <button type="button" className="btn btn--ghost btn--small" disabled={busy} onClick={() => decide(false)}>Decline</button>
        </div>
      </div>
    </li>
  );
}

/** Requests this person may decide: managers see their department's, admins see all. */
export function RequestReview({ budget, onChange, compact = false }: { budget?: number; onChange?: () => void; compact?: boolean }) {
  const pending = usePoll(() => api.get<CreditRequest[]>("/api/credits/review?status=pending"), 15000);
  const recent = usePoll(() => (compact ? Promise.resolve([] as CreditRequest[]) : api.get<CreditRequest[]>("/api/credits/review?status=done")), 0);
  const reload = () => {
    pending.reload();
    recent.reload();
    onChange?.();
  };
  return (
    <>
      {pending.error && <Notice kind="error">{pending.error}</Notice>}
      {pending.data && pending.data.length === 0 && !compact && <Empty title="No requests are waiting." />}
      {pending.data && pending.data.length > 0 && (
        <ul className="requests">{pending.data.map((r) => <PendingRequest key={r.id} r={r} onDone={reload} budget={budget} />)}</ul>
      )}
      {recent.data && recent.data.length > 0 && (
        <details className="section">
          <summary className="section__title">Decided recently</summary>
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>Who</th><th>Asked</th><th>Decision</th><th>By</th><th>When</th></tr></thead>
              <tbody>
                {recent.data.slice(0, 50).map((r) => (
                  <tr key={r.id}>
                    <td>{r.user.name || r.user.email}<span className="table__sub">{r.kind === "department" ? `${r.department?.name} budget` : r.department?.name ?? "No department"}</span></td>
                    <td className="num">{r.amount}<span className="table__sub">{r.reason}</span></td>
                    <td><RequestChip r={r} />{r.decision_note && <span className="table__sub">{r.decision_note}</span>}</td>
                    <td>{r.decided_by ?? ""}<span className="table__sub">{r.paid_from === "department" ? "From the department budget" : r.paid_from === "university" ? "New credits" : ""}</span></td>
                    <td>{fmtWhen(r.decided_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </>
  );
}

/** "Ask for credits" form; managers can also ask the admins for department budget. */
export function AskForCredits({ max: maxOwn, maxDept, isManager, deptName, reviewers, onSent }: {
  max: number; maxDept: number; isManager: boolean; deptName: string | null; reviewers: string[]; onSent: () => void;
}) {
  const [amount, setAmount] = useState(200);
  const [reason, setReason] = useState("");
  const [kind, setKind] = useState<"user" | "department">("user");
  const max = kind === "department" ? maxDept : maxOwn;
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  const send = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      await api.post("/api/credits/requests", { amount, reason, kind });
      setReason("");
      setMsg({ kind: "success", text: "Sent. You will see the answer below." });
      onSent();
    } catch (err) {
      setMsg({ kind: "error", text: errorText(err) });
    } finally {
      setBusy(false);
    }
  };

  const who = kind === "department" ? "the admins" : reviewers.length ? `${reviewers.join(", ")} (your department's manager${reviewers.length > 1 ? "s" : ""}) or an admin` : "the admins";
  return (
    <form className="ask" onSubmit={send}>
      <h2 className="section__title">Ask for credits</h2>
      {isManager && (
        <div className="choice choice--inline">
          <label className={cx("choice__opt", kind === "user" && "choice__opt--on")}>
            <input type="radio" name="ask-kind" checked={kind === "user"} onChange={() => setKind("user")} />
            <span className="choice__name">For me</span>
          </label>
          <label className={cx("choice__opt", kind === "department" && "choice__opt--on")}>
            <input type="radio" name="ask-kind" checked={kind === "department"} onChange={() => setKind("department")} />
            <span className="choice__name">For the {deptName} budget</span>
          </label>
        </div>
      )}
      <div className="presets" role="group" aria-label="Amount">
        {(kind === "department" ? [1000, 2000, 5000, 10000] : [100, 200, 500, 1000]).filter((v) => v <= max).map((v) => (
          <button type="button" key={v} className={cx("preset", amount === v && "preset--on")} onClick={() => setAmount(v)} aria-pressed={amount === v}>{v}</button>
        ))}
      </div>
      <label className="field">
        <span className="field__label">Credits</span>
        <input type="number" min={1} max={max} value={amount} onChange={(e) => setAmount(Number(e.target.value))} required />
      </label>
      <label className="field">
        <span className="field__label">What are they for?</span>
        <textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} required
          placeholder={kind === "department" ? "For example: GPU time for the 40 students of the Deep Learning course" : "For example: training my final year project model, about 10 GPU-hours"} />
      </label>
      {msg && <Notice kind={msg.kind}>{msg.text}</Notice>}
      <button className="btn btn--primary" disabled={busy}>{busy ? "Sending" : "Send request"}</button>
      <p className="small muted">Goes to {who}.</p>
    </form>
  );
}
