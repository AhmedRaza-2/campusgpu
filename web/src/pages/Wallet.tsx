import { FormEvent, useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorText, MyCredits, PaymentIntent, WalletInfo } from "../api";
import { ChooseDepartment, useAuth } from "../App";
import { Empty, Notice } from "../components";
import { credits, cx, fmtWhen, usePoll } from "../util";
import { AskForCredits, RequestChip } from "./Requests";

const KIND_LABEL: Record<string, string> = {
  topup: "Added credits",
  bonus: "Welcome credits",
  charge: "Booking",
  refund: "Refund",
  earning: "Earned from your shared GPU",
  adjust: "Adjusted by an admin",
  grant: "Credits given to you",
};

export function Wallet() {
  const { me } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const wallet = usePoll(() => api.get<WalletInfo>("/api/wallet"), 0);
  const mine = usePoll(() => api.get<MyCredits>("/api/credits/mine"), 20000);
  const [amount, setAmount] = useState(250);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const paid = params.get("paid");

  const start = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const intent = await api.post<PaymentIntent>("/api/wallet/topup", { amount });
      navigate(intent.checkout_url ?? `/pay/${intent.id}`);
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  };

  const w = wallet.data;
  return (
    <div className="page">
      <div className="page__head">
        <div>
          <h1 className="page__title">Credits</h1>
          <p className="page__lead">
            Bookings are paid with credits: the price of the GPU model per hour, for the time you book. Unused time comes back
            automatically. Need more? Ask your department's manager below.
          </p>
        </div>
      </div>
      {paid && <Notice kind="success">{credits(Number(paid))} added to your balance.</Notice>}
      {wallet.error && <Notice kind="error">{wallet.error}</Notice>}

      <div className="wallet">
        <section className="wallet__balance" aria-label="Balance">
          <p className="wallet__label">Your balance</p>
          <p className="wallet__amount">{credits(w?.balance ?? me.balance)}</p>
          {w && w.available !== w.balance && <p className="small muted">{credits(w.available)} available. The rest is held for requests in the queue{w.credit_limit ? " or comes from your credit line" : ""}.</p>}
          {me.department && (
            <p className="small">
              Department: <strong>{me.department.name}</strong>
              {mine.data && (mine.data.managers.length > 0 ? `, managed by ${mine.data.managers.join(", ")}` : ". No manager yet, so requests go to the admins")}.
            </p>
          )}
          <p className="small muted">
            Ways to get credits: welcome credits when you join, credits from your department's manager, and earnings when you share your own GPU.
          </p>
        </section>

        {mine.data && (
          <AskForCredits max={mine.data.max_request} maxDept={mine.data.max_department_request} isManager={mine.data.is_manager} deptName={mine.data.department?.name ?? null}
            reviewers={mine.data.managers} onSent={mine.reload} />
        )}
      </div>

      {!me.department && <section className="section"><ChooseDepartment /></section>}

      {mine.data && mine.data.requests.length > 0 && (
        <section className="section">
          <h2 className="section__title">Your requests</h2>
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>Asked</th><th className="num">Credits</th><th>For</th><th>Answer</th><th /></tr></thead>
              <tbody>
                {mine.data.requests.map((r) => (
                  <tr key={r.id}>
                    <td>{fmtWhen(r.created_at)}</td>
                    <td className="num">{r.amount}</td>
                    <td>{r.kind === "department" ? `${r.department?.name} budget` : "You"}<span className="table__sub">{r.reason}</span></td>
                    <td>
                      <RequestChip r={r} />
                      {r.decided_by && <span className="table__sub">by {r.decided_by}{r.decision_note ? `: ${r.decision_note}` : ""}</span>}
                    </td>
                    <td className="num">
                      {r.status === "pending" && (
                        <button className="btn btn--ghost btn--small" onClick={async () => {
                          try { await api.post(`/api/credits/requests/${r.id}/cancel`); } finally { mine.reload(); }
                        }}>Cancel</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <details className="section">
        <summary className="section__title">Buy credits (demo payment)</summary>
        <form className="wallet__topup" onSubmit={start}>
          <div className="presets" role="group" aria-label="Amount">
            {[100, 250, 500, 1000].map((v) => (
              <button type="button" key={v} className={cx("preset", amount === v && "preset--on")} onClick={() => setAmount(v)} aria-pressed={amount === v}>
                {v}
              </button>
            ))}
          </div>
          <label className="field">
            <span className="field__label">Or another amount</span>
            <input type="number" min={w?.limits.min ?? 50} max={w?.limits.max ?? 5000} value={amount} onChange={(e) => setAmount(Number(e.target.value))} />
          </label>
          {error && <Notice kind="error">{error}</Notice>}
          <button className="btn btn--primary" disabled={busy || me.status !== "active"}>{busy ? "Opening checkout" : `Add ${credits(amount)}`}</button>
          <p className="small muted">Payments use a demo gateway. No real money is charged.</p>
        </form>
      </details>

      <section className="section">
        <h2 className="section__title">History</h2>
        {w && w.ledger.length === 0 && <Empty title="No credit movements yet." />}
        {w && w.ledger.length > 0 && (
          <div className="tablewrap">
            <table className="table">
              <thead><tr><th>When</th><th>What</th><th className="num">Amount</th><th className="num">Balance</th></tr></thead>
              <tbody>
                {w.ledger.map((e) => (
                  <tr key={e.id}>
                    <td>{fmtWhen(e.created_at)}</td>
                    <td>
                      {KIND_LABEL[e.kind] ?? e.kind}
                      {e.booking_id && <> <Link to={`/sessions/${e.booking_id}`} className="table__sub">{e.note}</Link></>}
                      {!e.booking_id && e.note && e.kind !== "bonus" && <span className="table__sub">{e.note}</span>}
                    </td>
                    <td className={cx("num", e.amount > 0 ? "plus" : "minus")}>{e.amount > 0 ? `+${e.amount}` : e.amount}</td>
                    <td className="num">{e.balance_after}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

/** The mock payment gateway page (a real gateway would host this itself). */
export function Pay() {
  const { id = "" } = useParams();
  const { refresh } = useAuth();
  const navigate = useNavigate();
  const [intent, setIntent] = useState<PaymentIntent | null>(null);
  const [card, setCard] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get<PaymentIntent>(`/api/wallet/intents/${id}`).then(setIntent).catch((e) => setError(errorText(e)));
  }, [id]);

  const pay = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<PaymentIntent>(`/api/wallet/intents/${id}/confirm`, { card });
      if (r.ok) {
        await refresh();
        navigate(`/credits?paid=${r.amount}`);
        return;
      }
      setError(r.message ?? "The payment did not go through.");
      setIntent(r);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    try {
      await api.post(`/api/wallet/intents/${id}/cancel`);
    } finally {
      navigate("/credits");
    }
  };

  return (
    <div className="pay">
      <div className="pay__card">
        <p className="pay__demo">Demo payment page. No real money is charged.</p>
        <h1 className="pay__title">Pay for credits</h1>
        {intent && <p className="pay__amount">{credits(intent.amount)}</p>}
        {intent && intent.status !== "pending" && intent.status !== "failed" && (
          <Notice kind="warn">This payment is already {intent.status}. <Link to="/credits">Back to credits</Link></Notice>
        )}
        {error && <Notice kind="error">{error}</Notice>}
        {intent && (intent.status === "pending") && (
          <form onSubmit={pay} className="pay__form">
            <label className="field">
              <span className="field__label">Card number</span>
              <input inputMode="numeric" autoComplete="off" value={card} onChange={(e) => setCard(e.target.value)} placeholder="4242 4242 4242 4242" required />
              <span className="field__hint">Any 16 digits work. A number ending in 0002 is declined, to try the error case.</span>
            </label>
            <button className="btn btn--primary btn--block" disabled={busy}>{busy ? "Paying" : `Pay ${credits(intent.amount)}`}</button>
            <button type="button" className="btn btn--ghost btn--block" onClick={cancel}>Cancel and go back</button>
          </form>
        )}
        {intent && intent.status === "failed" && (
          <p className="small"><Link to="/credits">Start again from the credits page</Link></p>
        )}
      </div>
    </div>
  );
}
