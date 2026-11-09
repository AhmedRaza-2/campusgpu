import { ReactNode, useState } from "react";
import type { BookingStatus, Gpu, NodeInfo, TimelineData } from "./api";
import { STATUS_LABEL, cx, fmtTime, fmtWhen, gb, shortGpuName } from "./util";

/* ---------- GPU state words ---------------------------------------------------- */
export function gpuStateText(g: Gpu): string {
  switch (g.state) {
    case "free":
      if (g.unmanaged_busy) return "In use at the PC";
      return g.busy_until ? `Free until ${fmtTime(g.busy_until)}` : "Free";
    case "allocated":
      return g.busy_until ? `In use until ${fmtTime(g.busy_until)}` : "In use";
    case "offline":
      return "Lab PC offline";
    case "maintenance":
      return "Maintenance";
    case "disabled":
      return "Switched off";
    default:
      return "Not responding";
  }
}

function ledClass(g: Gpu): string {
  if (g.state === "free") return g.unmanaged_busy ? "led--busy" : "led--free";
  if (g.state === "allocated") return "led--busy";
  return "led--off";
}

function heat(util: number): string {
  if (util >= 75) return "hot";
  if (util >= 30) return "warm";
  return "cool";
}

/* ---------- LED strip in the header: one square per GPU -------------------------- */
export function PoolStrip({ nodes, queue }: { nodes: NodeInfo[]; queue: number }) {
  const gpus = nodes.flatMap((n) => n.gpus);
  const free = gpus.filter((g) => g.state === "free" && !g.unmanaged_busy).length;
  return (
    <div className="strip" aria-label={`${free} of ${gpus.length} GPUs are free`}>
      <div className="strip__leds" aria-hidden="true">
        {gpus.map((g) => (
          <span key={g.id} className={cx("led", ledClass(g))} title={`${g.state === "free" ? "Free" : gpuStateText(g)}`} />
        ))}
      </div>
      <span className="strip__text">
        {gpus.length === 0 ? "No GPUs connected" : `${free} of ${gpus.length} free`}
        {queue > 0 && <span className="strip__queue">{queue} waiting</span>}
      </span>
    </div>
  );
}

/* ---------- one GPU drawn as a card slot ------------------------------------------- */
export function GpuSlot({ gpu, onPick }: { gpu: Gpu; onPick?: (g: Gpu) => void }) {
  const pickable = Boolean(onPick) && gpu.state === "free";
  const text = gpuStateText(gpu);
  const showLoad = gpu.state === "allocated" || gpu.unmanaged_busy;
  const body = (
    <>
      <span className="slot__bay" aria-hidden="true">
        <span className={cx("led", ledClass(gpu))} />
        <span className="slot__index">{gpu.index}</span>
        {showLoad && <span className={`slot__fill slot__fill--${heat(gpu.util)}`} style={{ height: `${Math.max(4, gpu.util)}%` }} />}
      </span>
      <span className="slot__name">{shortGpuName(gpu.name)}</span>
      <span className="slot__meta">
        {gb(gpu.memory_mb)}
        {showLoad ? ` at ${gpu.util}%` : ""}
        {gpu.temp_c ? `, ${gpu.temp_c}°C` : ""}
      </span>
      <span className={cx("slot__state", `slot__state--${gpu.state}`)}>{text}</span>
    </>
  );
  const label = `GPU ${gpu.index}, ${shortGpuName(gpu.name)}, ${gb(gpu.memory_mb)}, ${text}`;
  return pickable ? (
    <button type="button" className="slot slot--pickable" onClick={() => onPick?.(gpu)} aria-label={`${label}. Book it`}>
      {body}
    </button>
  ) : (
    <div className="slot" aria-label={label} role="group">
      {body}
    </div>
  );
}

/* ---------- a lab PC: faceplate + GPU slots ----------------------------------------- */
export function Chassis({ node, onPick, extra }: { node: NodeInfo; onPick?: (g: Gpu) => void; extra?: ReactNode }) {
  const status =
    node.status === "online" ? "Online" : node.status === "offline" ? "Offline" : node.status === "maintenance" ? "Maintenance" : "Switched off";
  return (
    <section className={cx("chassis", node.status !== "online" && "chassis--down")} aria-label={`Lab PC ${node.name}`}>
      <header className="chassis__plate">
        <span className={cx("led", node.status === "online" ? "led--free" : node.status === "maintenance" ? "led--busy" : "led--off")} aria-hidden="true" />
        <h3 className="chassis__name">{node.name}</h3>
        <span className="chassis__status">{status}</span>
        <span className="chassis__rate">{node.rate} credits per GPU-hour</span>
      </header>
      <div className="chassis__slots">
        {node.gpus.length === 0 ? <p className="muted">No GPUs reported yet.</p> : node.gpus.map((g) => <GpuSlot key={g.id} gpu={g} onPick={onPick} />)}
      </div>
      {extra}
    </section>
  );
}

/* ---------- booking status ---------------------------------------------------------- */
export function StatusChip({ status }: { status: BookingStatus | string }) {
  const tone =
    status === "running" || status === "starting" ? "live"
      : status === "scheduled" ? "booked"
      : status === "queued" ? "waiting"
      : status === "stopping" ? "busy"
      : status === "failed" || status === "node_lost" ? "bad"
      : "done";
  return (
    <span className={`chip chip--${tone}`}>
      <span className="chip__mark" aria-hidden="true" />
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

/* ---------- notices & empty states ----------------------------------------------------- */
export function Notice({ kind = "info", children }: { kind?: "info" | "error" | "success" | "warn"; children: ReactNode }) {
  return (
    <div className={`notice notice--${kind}`} role={kind === "error" ? "alert" : "status"}>
      {children}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <p className="empty__title">{title}</p>
      {children && <div className="empty__body">{children}</div>}
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn btn--ghost btn--small"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          window.setTimeout(() => setDone(false), 1500);
        } catch {
          window.prompt("Copy this:", text);
        }
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

/* ---------- timeline: who has which GPU, when --------------------------------------------- */
export function Timeline({ data, ghost }: { data: TimelineData; ghost?: { start: string; end: string; gpuIds: number[] } | null }) {
  const from = new Date(data.from).getTime();
  const to = new Date(data.to).getTime();
  const now = new Date(data.now).getTime();
  const span = Math.max(1, to - from);
  const pos = (t: number) => `${(Math.min(Math.max(t, from), to) - from) / span * 100}%`;
  const width = (a: number, b: number) => `${Math.max(0.4, (Math.min(b, to) - Math.max(a, from)) / span * 100)}%`;
  const ticks: number[] = [];
  const first = new Date(from);
  first.setMinutes(0, 0, 0);
  first.setHours(first.getHours() + 1);
  for (let t = first.getTime(); t < to; t += 3600_000) if (new Date(t).getHours() % 3 === 0) ticks.push(t);

  if (data.gpus.length === 0) return <Empty title="No GPUs to show yet." />;
  let lastNode = "";
  return (
    <div className="tl" role="table" aria-label="GPU bookings over the next hours">
      <div className="tl__row tl__row--head" role="row">
        <span className="tl__label" role="columnheader">GPU</span>
        <span className="tl__track" role="columnheader">
          {ticks.map((t) => (
            <span key={t} className="tl__tick" style={{ left: pos(t) }}>
              {new Date(t).getHours() === 0 ? fmtWhen(new Date(t).toISOString()).replace(" 00:00", "") : fmtTime(new Date(t).toISOString())}
            </span>
          ))}
        </span>
      </div>
      {data.gpus.map((g) => {
        const showNode = g.node !== lastNode;
        lastNode = g.node;
        const ghostHere = ghost && ghost.gpuIds.includes(g.gpu_id);
        return (
          <div className={cx("tl__row", showNode && "tl__row--first")} role="row" key={g.gpu_id}>
            <span className="tl__label" role="rowheader">
              {showNode ? <strong>{g.node}</strong> : null}
              <span className="tl__gpu">GPU {g.index}</span>
            </span>
            <span className={cx("tl__track", g.node_status !== "online" && "tl__track--down")} role="cell">
              {ticks.map((t) => <span key={t} className="tl__grid" style={{ left: pos(t) }} />)}
              {g.busy.map((b, i) => {
                const a = new Date(b.start).getTime();
                const z = new Date(b.end).getTime();
                return (
                  <span
                    key={i}
                    className={cx("tl__bar", b.mine ? "tl__bar--mine" : "tl__bar--other", z < now && "tl__bar--past")}
                    style={{ left: pos(a), width: width(a, z) }}
                    title={`${b.mine ? b.title || "Your booking" : "Booked"}: ${fmtWhen(b.start)} to ${fmtTime(b.end)}`}
                  />
                );
              })}
              {ghostHere && ghost && (
                <span
                  className="tl__bar tl__bar--ghost"
                  style={{ left: pos(new Date(ghost.start).getTime()), width: width(new Date(ghost.start).getTime(), new Date(ghost.end).getTime()) }}
                  title="Your new booking"
                />
              )}
              <span className="tl__now" style={{ left: pos(now) }} aria-hidden="true" />
            </span>
          </div>
        );
      })}
      <div className="tl__legend">
        <span><i className="tl__key tl__key--mine" /> Your bookings</span>
        <span><i className="tl__key tl__key--other" /> Booked by others</span>
        {ghost && <span><i className="tl__key tl__key--ghost" /> The booking you are making</span>}
        <span><i className="tl__key tl__key--now" /> Now</span>
      </div>
    </div>
  );
}

/* ---------- utilisation chart (admin): one series, bars per hour ---------------------------- */
export function UtilChart({ series }: { series: { ts: string; gpu_hours: number; utilization: number }[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const max = 100;
  const active = hover !== null ? series[hover] : null;
  return (
    <figure className="uchart">
      <figcaption className="uchart__title">GPU utilization per hour, last 24 hours</figcaption>
      <div className="uchart__plot">
        {[0, 50, 100].map((v) => (
          <span key={v} className="uchart__grid" style={{ bottom: `${(v / max) * 100}%` }}>
            <span className="uchart__gridlabel">{v}%</span>
          </span>
        ))}
        <div className="uchart__bars" onMouseLeave={() => setHover(null)}>
          {series.map((p, i) => (
            <div
              key={p.ts}
              className={cx("uchart__col", hover === i && "uchart__col--on")}
              onMouseEnter={() => setHover(i)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              tabIndex={0}
              aria-label={`${fmtTime(p.ts)}: ${p.utilization}% (${p.gpu_hours} GPU-hours)`}
            >
              <span className="uchart__bar" style={{ height: `${Math.min(100, (p.utilization / max) * 100)}%` }} />
            </div>
          ))}
        </div>
        {active && hover !== null && (
          <div className="uchart__tip" style={{ left: `${((hover + 0.5) / series.length) * 100}%` }} role="status">
            <strong>{active.utilization}%</strong>
            <span>{fmtTime(active.ts)} to {fmtTime(new Date(new Date(active.ts).getTime() + 3600_000).toISOString())}</span>
            <span>{active.gpu_hours} GPU-hours</span>
          </div>
        )}
      </div>
      <div className="uchart__axis" aria-hidden="true">
        {series.map((p, i) => (
          <span key={p.ts}>{i % 6 === 0 ? fmtTime(p.ts) : ""}</span>
        ))}
      </div>
      <details className="uchart__table">
        <summary>Show as a table</summary>
        <table className="table">
          <thead><tr><th>Hour</th><th>Utilization</th><th>GPU-hours</th></tr></thead>
          <tbody>
            {series.map((p) => (
              <tr key={p.ts}><td>{fmtWhen(p.ts)}</td><td>{p.utilization}%</td><td>{p.gpu_hours}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
