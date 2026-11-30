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
  corrected_from: string | null;
  correction_note: string | null;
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

async function attendancePost(path: string, payload: object): Promise<Punch> {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : body?.detail?.[0]?.msg ?? "Unable to save punch.");
  }
  return response.json();
}

export function recordPunch(kind: PunchKind, shiftId: string, requestId: string) {
  return attendancePost("/api/me/punch", { kind, shift_id: shiftId || null, request_id: requestId });
}

export function correctPunch(punch: Punch, timestamp: string, note: string) {
  return attendancePost(`/api/attendance/${encodeURIComponent(punch.shift_id ?? "")}/correct`, {
    employee_id: punch.employee_id, punch_id: punch.id, punched_at: timestamp, note,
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
