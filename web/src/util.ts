import { useCallback, useEffect, useRef, useState } from "react";
import { errorText } from "./api";

/** Load data now and every `ms` milliseconds (slower while the tab is hidden). */
export function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fnRef = useRef(fn);
  fnRef.current = fn;

  const load = useCallback(async () => {
    try {
      const value = await fnRef.current();
      setData(value);
      setError(null);
      return value;
    } catch (e) {
      setError(errorText(e));
      return null;
    }
  }, []);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const run = async () => {
      await load();
      if (alive && ms > 0) timer = window.setTimeout(run, document.hidden ? ms * 4 : ms);
    };
    run();
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, error, reload: load, setData };
}

export function cx(...names: (string | false | null | undefined)[]): string {
  return names.filter(Boolean).join(" ");
}

const timeFmt = new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat([], { weekday: "short", day: "numeric", month: "short" });

export function fmtTime(iso?: string | null): string {
  return iso ? timeFmt.format(new Date(iso)) : "";
}

function sameDay(a: Date, b: Date) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** "today 14:30", "tomorrow 09:00", "Fri 14 Nov 10:15" */
export function fmtWhen(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  if (sameDay(d, now)) return `today ${timeFmt.format(d)}`;
  if (sameDay(d, tomorrow)) return `tomorrow ${timeFmt.format(d)}`;
  return `${dayFmt.format(d)} ${timeFmt.format(d)}`;
}

export function fmtDuration(min: number): string {
  if (min < 60) return `${Math.round(min)} min`;
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

export function fmtAgo(iso?: string | null): string {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export function fmtIn(iso?: string | null): string {
  if (!iso) return "";
  const s = (new Date(iso).getTime() - Date.now()) / 1000;
  if (s <= 30) return "now";
  if (s < 3600) return `in ${Math.round(s / 60)} min`;
  return `in ${fmtDuration(s / 60)}`;
}

export const gb = (mb: number) => `${Math.round(mb / 1024)} GB`;

/** A unique id per booking attempt, so a double click or a retried request never books twice. */
export function newRequestId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

export const credits =(n: number) => `${n.toLocaleString()} credit${Math.abs(n) === 1 ? "" : "s"}`;

export const STATUS_LABEL: Record<string, string> = {
  queued: "Waiting for a GPU",
  scheduled: "Booked",
  starting: "Starting",
  running: "Running",
  stopping: "Stopping",
  completed: "Finished",
  failed: "Failed",
  cancelled: "Cancelled",
  node_lost: "Lab PC went offline",
  expired: "Expired",
};

export const OPEN_STATUSES = ["queued", "scheduled", "starting", "running", "stopping"];

export function shortGpuName(name: string): string {
  return name.replace(/^NVIDIA\s+/i, "").replace(/^GeForce\s+/i, "").replace(/\s*\(simulated\)/i, "");
}

/** Local "YYYY-MM-DD" for a date input. */
export function localDateValue(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
