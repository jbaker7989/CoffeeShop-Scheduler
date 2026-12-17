import type { AutoLogoutAlert, UnscheduledApproval } from "./attendance-api";

// CS-116: a queue lookup is loading, a validated success, an access failure, or a
// load failure. Empty is only ever a successful array of length zero.
export type QueueState<T> =
  | { status: "loading" }
  | { status: "ready"; rows: T[] }
  | { status: "denied"; code: 401 | 403 }
  | { status: "error"; reason: "network" | "http" | "malformed" };

export type QueueLoader<T> = (signal: AbortSignal) => Promise<QueueState<T> | null>;

const LOOKUP_TIMEOUT_MS = 15_000;

type Row = Record<string, unknown>;
const isObject = (value: unknown): value is Row => typeof value === "object" && value !== null && !Array.isArray(value);
const isId = (value: unknown) => typeof value === "string" && value.length > 0;
const isEmployeeId = (value: unknown) => Number.isSafeInteger(value);
const isNullableText = (value: unknown) => value === null || typeof value === "string";
const isTimestamp = (value: unknown) => typeof value === "string" && Number.isFinite(Date.parse(value));
const isDate = (value: unknown) => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
  && Number.isFinite(Date.parse(`${value}T00:00:00Z`))
  && new Date(`${value}T00:00:00Z`).toISOString().startsWith(value);

// Only fields that rendering reads are checked; an invalid timestamp would
// otherwise make Intl.DateTimeFormat throw during render.
export function isUnscheduledApprovalRow(value: unknown): boolean {
  return isObject(value) && isId(value.id) && isEmployeeId(value.employee_id)
    && isNullableText(value.employee_name) && isTimestamp(value.punched_at);
}

export function isAutoLogoutAlertRow(value: unknown): boolean {
  return isObject(value) && isId(value.id) && isEmployeeId(value.employee_id)
    && isNullableText(value.employee_name) && isTimestamp(value.auto_logout_at)
    && (value.read_at === null || isTimestamp(value.read_at));
}

export function isTimeOffRequestRow(value: unknown): boolean {
  return isObject(value) && isId(value.id) && isEmployeeId(value.employee_id)
    && isDate(value.start_date) && isDate(value.end_date) && isNullableText(value.reason);
}

// Requests use window.fetch so the CS-113 SessionRecoveryBoundary adapter adds the
// tenant prefix and its single bounded renewal on 401. Returns null when the caller
// aborted, so an obsolete lookup never produces a state.
export async function loadQueue<T>(
  path: string, key: string, isRow: (value: unknown) => boolean, signal: AbortSignal,
): Promise<QueueState<T> | null> {
  let response: Response;
  try {
    response = await fetch(path, {
      credentials: "same-origin", cache: "no-store",
      signal: AbortSignal.any([signal, AbortSignal.timeout(LOOKUP_TIMEOUT_MS)]),
    });
  } catch {
    return signal.aborted ? null : { status: "error", reason: "network" };
  }
  if (signal.aborted) return null;
  if (response.status === 401 || response.status === 403) return { status: "denied", code: response.status };
  if (!response.ok) return { status: "error", reason: "http" };
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    return signal.aborted ? null : { status: "error", reason: "malformed" };
  }
  if (signal.aborted) return null;
  const rows = isObject(body) ? body[key] : undefined;
  if (!Array.isArray(rows) || !rows.every(isRow)) return { status: "error", reason: "malformed" };
  return { status: "ready", rows: rows as T[] };
}

// A timezone the browser cannot format falls back to UTC (rendered with its zone
// name) rather than throwing while rendering otherwise valid rows.
export function displayTimezone(timezone: string): string {
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: timezone });
    return timezone;
  } catch {
    return "UTC";
  }
}

export type TimeOffRequest = {
  id: string;
  employee_id: number;
  start_date: string;
  end_date: string;
  reason: string | null;
  status: string;
};

// Stable module-level loaders: each panel's hook keys its initial lookup on them.
export const loadUnscheduledApprovals: QueueLoader<UnscheduledApproval> = (signal) =>
  loadQueue("/api/attendance/unscheduled-approvals", "approvals", isUnscheduledApprovalRow, signal);
export const loadAutoLogoutAlerts: QueueLoader<AutoLogoutAlert> = (signal) =>
  loadQueue("/api/attendance/auto-logout-alerts", "alerts", isAutoLogoutAlertRow, signal);
export const loadTimeOffRequests: QueueLoader<TimeOffRequest> = (signal) =>
  loadQueue("/api/time-off?status_filter=requested", "requests", isTimeOffRequestRow, signal);
