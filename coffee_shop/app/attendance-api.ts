export const punchLabels = {
  clock_in: "Clock in",
  clock_out: "Clock out",
  break_start: "Start break",
  break_end: "End break",
};

export type PunchKind = keyof typeof punchLabels;
export type Punch = {
  id: string;
  employee_id: number;
  shift_id: string | null;
  kind: PunchKind;
  punched_at: string;
  source?: "employee" | "manager" | "device" | "system";
  corrected_from: string | null;
  correction_note: string | null;
};
// A system-sourced punch is one the 8-hour auto-logout sweep created.
export const isAutoLogout = (punch: Pick<Punch, "source">) => punch.source === "system";
export type SessionReview = {
  clock_in_id: string | null;
  clock_in: string | null;
  clock_out: string | null;
  recorded_minutes: number | null;
  incomplete: boolean;
  approval_status: "pending" | "approved" | "rejected" | "no_record";
  review_label: string;
  review_origin: "unlinked" | "business_date_mismatch";
  approval_id?: string | null;
  decided_at?: string | null;
  decided_by?: string | null;
};
export type Variance = {
  employee_id: number;
  day: string;
  location_id: number | null;
  scheduled_minutes: number;
  actual_minutes: number | null;
  variance_minutes: number | null;
  late_minutes: number;
  early_leave_minutes: number;
  overtime_minutes: number;
  incomplete: boolean;
  unscheduled: boolean;
  punches: Punch[];
  sessions?: SessionReview[];
};
export type Timesheet = { today: string; week: string; timezone: string; rows: Variance[] };
export type ClockData = Pick<Timesheet, "today" | "timezone"> & {
  today_punches: Punch[];
  shifts: { shift_id: string; location_id: number | null; start_at: string; end_at: string }[];
};
export type AttendanceBoard = {
  day: string;
  timezone: string;
  rows: Variance[];
  employees: { employee_id: number; first_name: string | null; last_name: string | null }[];
};

export function localTime(timestamp: string, timezone: string) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, hour: "numeric", minute: "2-digit", timeZoneName: "short",
  }).format(new Date(timestamp));
}

// Render a minutes count as hours and minutes, e.g. 450 → "7h 30m", 45 → "45m", -15 → "-15m".
export function formatHoursMinutes(mins: number | null): string {
  if (mins === null) return "—";
  const sign = mins < 0 ? "-" : "";
  const total = Math.abs(Math.round(mins));
  const hours = Math.floor(total / 60);
  const minutes = total % 60;
  return hours > 0 ? `${sign}${hours}h ${minutes}m` : `${sign}${minutes}m`;
}

// The earliest clock-in (the "login time") among a row's punches, or null if none.
export function firstClockInAt(punches: Punch[]): string | null {
  const ins = punches.filter((punch) => punch.kind === "clock_in");
  if (!ins.length) return null;
  return ins.reduce((earliest, punch) => (earliest.punched_at <= punch.punched_at ? earliest : punch)).punched_at;
}

export class AttendanceRequestError extends Error {
  code: string;
  status: number;
  constructor(message: string, code: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function attendancePost<T = Punch>(path: string, payload: object): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new AttendanceRequestError(
      typeof body?.detail === "string" ? body.detail : body?.detail?.message ?? body?.detail?.[0]?.msg ?? "Unable to save punch.",
      body?.detail?.code ?? "request_failed", response.status,
    );
  }
  return response.json();
}

export function recordPunch(kind: PunchKind, shiftId: string, requestId: string, managerId?: string) {
  return attendancePost("/api/me/punch", {
    kind, shift_id: shiftId || null, request_id: requestId,
    ...(managerId ? { manager_id: managerId } : {}),
  });
}

export type Manager = { id: string; email: string; role: string };

export async function fetchManagers(): Promise<Manager[]> {
  const response = await fetch("/api/me/managers", { credentials: "same-origin", cache: "no-store" });
  if (!response.ok) throw new Error("Unable to load managers.");
  const body = await response.json();
  return Array.isArray(body.managers) ? body.managers : [];
}

export type UnscheduledApproval = {
  id: string;
  employee_id: number;
  employee_name: string | null;
  manager_id: string;
  punched_at: string;
  status: "pending" | "approved" | "rejected";
  created_at: string;
};

export async function fetchUnscheduledApprovals(): Promise<UnscheduledApproval[]> {
  const response = await fetch("/api/attendance/unscheduled-approvals", {
    credentials: "same-origin", cache: "no-store",
  });
  if (!response.ok) throw new Error("Unable to load approvals.");
  const body = await response.json();
  return Array.isArray(body.approvals) ? body.approvals : [];
}

export async function decideUnscheduledApproval(id: string, decision: "approve" | "reject") {
  const path = `/api/attendance/unscheduled-approvals/${encodeURIComponent(id)}/decide`;
  const init = {
    method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision }),
  } satisfies RequestInit;
  // A lost response may follow a committed transition. The same scoped request
  // is idempotent and returns the stored actor/time rather than deciding again.
  let response: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      response = await fetch(path, init);
      if (attempt === 0 && [408, 502, 503, 504].includes(response.status)) continue;
      break;
    } catch (error) {
      if (attempt === 1) throw error;
    }
  }
  if (!response) throw new Error("Unable to update the approval.");
  if (response.status === 409) {
    const body = await response.json();
    const recorded = body?.detail?.approval;
    if (recorded?.id === id && ["approved", "rejected"].includes(recorded.status)) return recorded;
  }
  if (!response.ok) throw new Error("Unable to update the approval.");
  return response.json();
}

export type CorrectionProjection = {
  scheduled_minutes: number;
  actual_minutes: number | null;
  variance_minutes: number | null;
  incomplete: boolean;
};
export type CorrectionPreview = {
  original_timestamp: string;
  proposed_timestamp: string;
  timezone: string;
  review_revision: string;
  date_movement: boolean;
  validation_message: string | null;
  projections: { day: string; location_id: number | null; before: CorrectionProjection | null; after: CorrectionProjection | null }[];
};

export function previewCorrection(punch: Punch, timestamp: string, note: string) {
  return attendancePost<CorrectionPreview>(`/api/attendance/${encodeURIComponent(punch.shift_id ?? "")}/correct/preview`, {
    employee_id: punch.employee_id, punch_id: punch.id, punched_at: timestamp, note,
  });
}

export async function fetchCorrectionChain(punch: Punch): Promise<{ effective_punch: Punch; chain: Punch[] }> {
  const response = await fetch(
    `/api/attendance/${encodeURIComponent(punch.shift_id ?? "")}/correct/${encodeURIComponent(punch.id)}?employee_id=${punch.employee_id}`,
    { credentials: "same-origin", cache: "no-store", signal: AbortSignal.timeout(15000) },
  );
  if (!response.ok) throw new Error("Unable to read the current punch and correction chain. Retry the read before approving.");
  return response.json();
}

export function correctPunch(punch: Punch, timestamp: string, note: string, reviewRevision: string) {
  return attendancePost(`/api/attendance/${encodeURIComponent(punch.shift_id ?? "")}/correct`, {
    employee_id: punch.employee_id, punch_id: punch.id, punched_at: timestamp, note, review_revision: reviewRevision,
  });
}

export function timesheetPath(week?: string) {
  return "/me/timesheet" + (week ? `?week=${encodeURIComponent(week)}` : "");
}

export function attendancePath(day?: string, store?: string) {
  const params = new URLSearchParams();
  if (day) params.set("day", day);
  if (store) params.set("store", store);
  return "/attendance" + (params.size ? `?${params}` : "");
}

export type AutoLogoutAlert = {
  id: string;
  employee_id: number;
  employee_name: string | null;
  auto_logout_at: string;
  created_at: string;
  read_at: string | null;
};

export async function fetchAutoLogoutAlerts(): Promise<AutoLogoutAlert[]> {
  const response = await fetch("/api/attendance/auto-logout-alerts", {
    credentials: "same-origin", cache: "no-store",
  });
  if (!response.ok) throw new Error("Unable to load auto-logout alerts.");
  const body = await response.json();
  return Array.isArray(body.alerts) ? body.alerts : [];
}

export async function runAutoLogout(): Promise<number> {
  const response = await fetch("/api/attendance/auto-logout/run", {
    method: "POST", credentials: "same-origin",
  });
  if (!response.ok) throw new Error("Unable to run the auto-logout sweep.");
  const body = await response.json();
  return typeof body.auto_logged_out === "number" ? body.auto_logged_out : 0;
}

export async function markAutoLogoutAlertRead(id: string) {
  const response = await fetch(`/api/attendance/auto-logout-alerts/${encodeURIComponent(id)}/read`, {
    method: "POST", credentials: "same-origin",
  });
  if (!response.ok) throw new Error("Unable to update the alert.");
  return response.json();
}

export type CoverRequest = {
  id: string;
  employee_id: number;
  first_name: string | null;
  last_name: string | null;
  location_id: number | null;
  start_at: string;
  status: "open" | "resolved" | "cancelled";
  resolution: string | null;
};

export type CoverRequestList = { requests: CoverRequest[]; timezone: string; truncated: boolean };
