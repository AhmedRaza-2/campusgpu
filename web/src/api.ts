// Typed access to the CampusGPU server API.

export type Role = "student" | "faculty" | "external" | "admin";

export interface Me {
  id: number;
  email: string;
  name: string;
  picture: string;
  role: Role;
  status: "active" | "pending" | "blocked";
  balance: number;
  credit_limit: number;
  is_internal: boolean;
  created_at?: string;
  last_login_at?: string | null;
  sign_in?: "google" | "password" | "";
  department: DeptBrief | null;
  is_manager: boolean;
  signup_note?: string;
}

export interface DeptBrief { id: number; name: string; code: string }

export interface AuthConfig {
  app_name: string;
  google: boolean;
  dev_login: boolean;
  dev_login_key_required: boolean;
  password_login: boolean;
  access_requests: boolean;
  invite_key_required: boolean;
  allow_external: boolean;
  allow_all: boolean;
  uni_rules_configured: boolean;
}

export type GpuState = "free" | "allocated" | "offline" | "maintenance" | "disabled" | "unhealthy" | "off_hours";

export interface Gpu {
  id: number;
  node_id: number;
  index: number;
  name: string;
  memory_mb: number;
  util: number;
  mem_used_mb: number;
  temp_c: number;
  healthy: boolean;
  unmanaged_busy: boolean;
  state: GpuState;
  busy_until: string | null;
}

export interface NodeInfo {
  id: number;
  name: string;
  lab: string;
  status: string;
  runner: string;
  gpu_source: string;
  rate: number;
  allow_external: boolean;
  last_seen: string | null;
  gpus: Gpu[];
  tunnel: boolean;
  free_gpus: number;
  owner_name: string | null;
  owner_email?: string | null;
  share_start_min: number | null;
  share_end_min: number | null;
  shared_now: boolean;
  rate_mode: "auto" | "manual";       // auto = the price of its GPU model
  department: DeptBrief | null;       // only this department may use it
  usable: boolean;                    // may I book it?
  draining?: boolean;                 // not bookable any more, finishing the session that is running
  hostname?: string;
  os?: string;
  agent_version?: string;
  agent_outdated?: boolean;
  cpu_count?: number;
  ram_gb?: number;
  admin_state?: string;
  notes?: string;
  offline_since?: string | null;
  created_at?: string;
}

export interface Totals {
  nodes: number;
  nodes_online: number;
  gpus: number;
  free: number;
  allocated: number;
  unavailable: number;
}

export interface ClusterOverview {
  nodes: NodeInfo[];
  totals: Totals;
  queue_length: number;
  server_time: string;
}

export interface PublicStatus {
  gpus_total: number;
  gpus_free: number;
  gpus_busy: number;
  nodes_online: number;
  queue_length: number;
}

export type BookingStatus =
  | "queued" | "scheduled" | "starting" | "running" | "stopping"
  | "completed" | "failed" | "cancelled" | "node_lost" | "expired";

export interface Booking {
  id: string;
  title: string;
  status: BookingStatus;
  mode: "asap" | "reserve";
  workload_type: "script" | "jupyter";
  gpu_count: number;
  duration_min: number;
  node: { id: number; name: string; lab: string } | null;
  gpus: { id: number; index: number; name: string }[];
  start_at: string | null;
  end_at: string | null;
  eta_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  price: number;
  price_hold: number;
  refunded: number;
  exit_code: number | null;
  end_reason: string;
  has_artifacts: boolean;
  log_size: number;
  created_at: string;
  min_memory_mb: number;
  model_filter: string;
  bundle_name: string | null;
  command?: string;
  image?: string;
  session_url?: string;
  user?: { id: number; email: string; name: string; role: Role };
  group_id: string | null;
  attempt: number;
  retry_of: string | null;
  retried_by: string | null;
  idle_release_at: string | null;      // the GPU goes back to the pool at this time unless...
  idle_reason: "no_show" | "idle" | null; // ...the session is opened (no_show) or used (idle)
  opened_at: string | null;            // first time the person opened their JupyterLab
}

/** "Add time": what can be added after the current end, and the price of each step. */
export interface ExtendInfo {
  end_at: string | null;
  options: { minutes: number; price: number; end_at: string }[];
}

/** A setup link for adding a GPU computer (admin lab PC or a user's own computer). */
export interface CodeInfo {
  code: string;
  label: string;
  expires_at: string;
  server: string;
  reach: "this-computer" | "local-network" | "internet";
  no_admin: boolean;
  join_command: string;
  join_file_url: string;
  register_command: string;
  installer_command: string;
}

export interface CodeStatus { status: "waiting" | "connected" | "expired"; node: NodeInfo | null }

export interface SharedNode extends NodeInfo {
  returns_at: string | null;          // when the last running session ends at the latest
  sharing: "on" | "paused" | "off";
  earned: number;
  sessions_served: number;
  gpu_hours_served: number;
  running_now: number;
}

export interface ShareInfo {
  can_share: boolean;
  owner_share_pct: number;
  default_rate: number;
  department: DeptBrief | null;
  update_command: string;
  update_file_url: string;
}

export interface RunGroup {
  group_id: string;
  title: string;
  kind: "sweep" | "split";
  runs: (Booking & { args: string; part: number })[];
  replaced: (Booking & { part: number })[];   // attempts lost with their PC and re-run elsewhere
  stats: GroupStats;
}

/** How well a parallel run went, measured from the parts' real start and end times. */
export interface GroupStats {
  parts: number;
  completed: number;
  running: number;
  waiting: number;
  failed: number;
  retries: number;
  busy_s: number;      // GPU time of all parts together (= one GPU doing them in turn)
  wall_s: number;      // first start -> last finish
  wasted_s: number;    // GPU time lost with failed PCs (re-done)
  wait_s: number;      // request -> first part started
  speedup: number | null;
  efficiency: number | null;
  imbalance: number | null;
  done: boolean;
}

export interface Quote {
  ok: boolean;
  price: number;
  message: string;
  start_at: string | null;
  end_at: string | null;
  node: string | null;
  gpu_ids?: number[];
  starts_now: boolean;
  queued: boolean;
  multiplier_pct?: number;
  rate?: number;
  suggestion?: { start_at: string; node: string };
  no_show_minutes?: number;           // a notebook nobody opens in this time goes back to the pool
}

export interface LedgerRow {
  id: number;
  amount: number;
  kind: string;
  booking_id: string | null;
  note: string;
  balance_after: number;
  created_at: string;
}

export interface WalletInfo {
  balance: number;
  available: number;
  credit_limit: number;
  ledger: LedgerRow[];
  limits: { min: number; max: number };
  can_buy: boolean;                   // the demo payment page is switched on (never on the public site)
}

/** "Please give me (or my department) more credits." */
export interface CreditRequest {
  id: string;
  kind: "user" | "department";
  amount: number;
  reason: string;
  status: "pending" | "approved" | "rejected" | "cancelled";
  granted: number;
  paid_from: "" | "department" | "university";
  created_at: string;
  decided_at: string | null;
  decision_note: string;
  decided_by: string | null;
  user: { id: number; name: string; email: string; role: Role; balance: number };
  department: DeptBrief | null;
}

export interface MyCredits {
  requests: CreditRequest[];
  department: DeptBrief | null;
  managers: string[];
  is_manager: boolean;
  max_request: number;
  max_department_request: number;
}

export interface FairShare {
  usage_gpu_hours: number;
  usage_pct: number;
  share: number;
  share_pct: number;
  factor: number;
  bonus: number;
}

export interface DeptMember extends Me { gpu_hours: number; sessions: number; spent: number }

export interface DeptPage {
  department: DeptBrief & { budget: number; share: number };
  fairshare: Partial<FairShare>;
  members: DeptMember[];
  managers: { id: number; name: string; email: string }[];
  totals: { members: number; gpu_hours_30d: number; spent_30d: number; granted_30d: number; pending_requests: number };
  pcs: { id: number; name: string; status: string; rate: number; gpus: string[]; owner_name: string | null }[];
  history: { id: number; amount: number; kind: string; note: string; balance_after: number; who: string | null; by: string | null; created_at: string }[];
}

export interface AdminDept extends DeptBrief {
  budget: number;
  share: number;
  members: number;
  pcs: number;
  managers: string[];
  pending_requests: number;
  fairshare: Partial<FairShare>;
}

export interface AdminDepts { departments: AdminDept[]; no_department: { members: number; fairshare: Partial<FairShare> } }

export interface PriceInfo {
  prices: { id: number; pattern: string; rate: number }[];
  default_rate: number;
  models: { model: string; example: string; memory_mb: number; gpus: number; rate: number; matched_by: string | null; suggested: number }[];
}

export interface AuditReport {
  ok: boolean;
  checks: { name: string; ok: boolean; detail: string }[];
  totals: { people: number; departments: number };
  by_kind: Record<string, number>;
  checked_at: string;
}

export interface PaymentIntent {
  id: string;
  amount: number;
  status: "pending" | "succeeded" | "failed" | "cancelled";
  provider: string;
  created_at: string;
  confirmed_at: string | null;
  checkout_url?: string;
  ok?: boolean;
  message?: string;
}

export interface TimelineData {
  from: string;
  to: string;
  now: string;
  gpus: {
    gpu_id: number;
    node_id: number;
    node: string;
    index: number;
    name: string;
    memory_mb: number;
    node_status: string;
    busy: { start: string; end: string; mine: boolean; title: string; status: string; booking_id: string | null; closed?: boolean }[];
  }[];
}

export interface LogChunk {
  offset: number;
  next: number;
  size: number;
  data: string;
  done: boolean;
}

export class ApiError extends Error {
  status: number;
  data: unknown;
  constructor(status: number, message: string, data: unknown) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const init: RequestInit = { method, credentials: "same-origin", headers };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    let message = `The server answered ${res.status}`;
    if (data && typeof data === "object" && "detail" in data) {
      const detail = (data as { detail: unknown }).detail;
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail) && detail[0] && typeof detail[0] === "object" && "msg" in detail[0]) {
        message = String((detail[0] as { msg: unknown }).msg);
      }
    }
    throw new ApiError(res.status, message, data);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body: unknown = {}) => request<T>("POST", path, body),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
};

export function errorText(e: unknown): string {
  if (e instanceof TypeError) return "Cannot reach the server. Check your connection and try again.";
  return e instanceof Error ? e.message : String(e);
}
