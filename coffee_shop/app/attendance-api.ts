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
export type ReviewStatus = "pending" | "approved" | "rejected" | "none";
// Review labels only: neither Approved nor Disputed says whether time is payable (CS-112).
export const reviewLabels: Record<ReviewStatus, string> = {
  pending: "Pending review", approved: "Approved", rejected: "Disputed", none: "No approval record",
};
export type AttendanceSession = {
  clock_in_id: string | null;
  clock_in_at: string | null;
  clock_out_at: string | null;
  recorded_minutes: number | null;
  incomplete: boolean;
  origin: "scheduled" | "unscheduled" | "off_schedule_day";
  review: { status: ReviewStatus; decided_at: string | null; decided_by?: string | null } | null;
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
  sessions?: AttendanceSession[];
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
  // Corrected punch ID → the immediate predecessor's time, for the before/after display.
  previous_punch_times?: Record<string, string>;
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

// A failed attendance request. `code` is the gateway's stable reason (CS-111), or "network" when
// no response arrived, so a lost approval can be told apart from a rejected one.
export class AttendanceRequestError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "AttendanceRequestError";
    this.status = status;
    this.code = code;
  }
}

async function attendancePost<T = Punch>(path: string, payload: object): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch {
    throw new AttendanceRequestError("The server did not respond.", 0, "network");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    if (typeof detail?.code === "string") {
      throw new AttendanceRequestError(String(detail.message ?? "Unable to save punch."), response.status, detail.code);
    }
    throw new AttendanceRequestError(
      typeof detail === "string" ? detail : detail?.[0]?.msg ?? "Unable to save punch.", response.status,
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

// Rejects with a coded AttendanceRequestError: "decision_conflict" carries the recorded decision's
// message, and "network" means the decision may or may not have been recorded.
export function decideUnscheduledApproval(id: string, decision: "approve" | "reject") {
  return attendancePost<{ id: string; status: string; decided_at: string; replayed: boolean }>(
    `/api/attendance/unscheduled-approvals/${encodeURIComponent(id)}/decide`, { decision },
  );
}

export type CorrectionProjection = {
  scheduled_minutes: number;
  actual_minutes: number | null;
  variance_minutes: number | null;
  incomplete: boolean;
  unscheduled: boolean;
};
export type CorrectionPreview = {
  punch_id: string;
  employee_id: number;
  shift_id: string;
  kind: PunchKind;
  timezone: string;
  original_punched_at: string;
  proposed_punched_at: string;
  date_moved: boolean;
  rows: {
    business_date: string;
    location_id: number | null;
    before: CorrectionProjection | null;
    after: CorrectionProjection | null;
  }[];
  validation: { code: string; message: string } | null;
  revision: string | null;
};

const correctionPath = (punch: Punch) => `/api/attendance/${encodeURIComponent(punch.shift_id ?? "")}/correct`;

// Read-only: the server projects the correction with the board calculation and writes nothing.
export function previewCorrection(punch: Punch, timestamp: string, note: string) {
  return attendancePost<CorrectionPreview>(`${correctionPath(punch)}/preview`, {
    employee_id: punch.employee_id, punch_id: punch.id, punched_at: timestamp, note,
  });
}

export function correctPunch(punch: Punch, timestamp: string, note: string, revision: string) {
  return attendancePost(correctionPath(punch), {
    employee_id: punch.employee_id, punch_id: punch.id, punched_at: timestamp, note, revision,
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
