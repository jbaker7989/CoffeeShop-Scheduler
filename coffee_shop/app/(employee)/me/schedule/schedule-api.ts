export type ScheduleIdentity = { tenantId: string; employeeId: number };

type EmployeeShift = {
  shift_id: string;
  location_id: number | null;
  date: string;
  start_at: string;
  end_at: string;
  role: string | null;
  station_id: string | null;
  is_meal_break_covered: boolean | null;
};

type Schedule = {
  tenant_id: string;
  employee_id: number;
  week_start: string;
  timezone: string;
  shifts: EmployeeShift[];
};
export type ScheduleResult =
  | { kind: "live"; payload: Schedule }
  | { kind: "cached"; payload: Schedule; updatedAt: string }
  | { kind: "unavailable" };

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value) && Number.isFinite(Date.parse(value));
}

function isShift(value: unknown): value is EmployeeShift {
  return isRecord(value)
    && typeof value.shift_id === "string"
    && (value.location_id === null || Number.isInteger(value.location_id))
    && typeof value.date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value.date)
    && isTimestamp(value.start_at) && isTimestamp(value.end_at)
    && (value.role === null || typeof value.role === "string")
    && (value.station_id === null || typeof value.station_id === "string")
    && (value.is_meal_break_covered === null || typeof value.is_meal_break_covered === "boolean");
}

function isSchedule(value: unknown, weekStart: string): value is Schedule {
  if (!isRecord(value) || typeof value.tenant_id !== "string" || !Number.isInteger(value.employee_id)
    || value.week_start !== weekStart || typeof value.timezone !== "string"
    || !Array.isArray(value.shifts) || !value.shifts.every(isShift)) return false;
  // Reject a timezone the weekly grid cannot format. Both callers catch malformed data.
  new Intl.DateTimeFormat("en", { timeZone: value.timezone });
  return true;
}

function matchesIdentity(payload: Schedule, identity: ScheduleIdentity): boolean {
  return payload.tenant_id === identity.tenantId && payload.employee_id === identity.employeeId;
}

export function currentScheduleWeek(timezone: string, now = new Date()): string {
  const local = new Intl.DateTimeFormat("en-CA", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(now);
  const parts = Object.fromEntries(local.map(({ type, value }) => [type, value]));
  const day = new Date(`${parts.year}-${parts.month}-${parts.day}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() - (day.getUTCDay() + 6) % 7);
  return day.toISOString().slice(0, 10);
}

export function resolveScheduleWeek(value: unknown, timezone: string, now = new Date()): string {
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value)) {
    const date = new Date(value + "T00:00:00Z");
    if (date.getUTCDay() === 1 && date.toISOString().slice(0, 10) === value) return value;
  }
  return currentScheduleWeek(timezone, now);
}

export function scheduleCacheKey({ tenantId, employeeId }: ScheduleIdentity, weekStart: string): string {
  return `coffee-scheduler:my-schedule:v1:${tenantId}:${employeeId}:${weekStart}`;
}

export async function readSchedule(
  identity: ScheduleIdentity, weekStart: string, signal?: AbortSignal,
): Promise<ScheduleResult> {
  const key = scheduleCacheKey(identity, weekStart);
  try {
    const response = await fetch(`/api/me/schedule?week_start=${encodeURIComponent(weekStart)}`, {
      credentials: "same-origin", cache: "no-store", signal,
    });
    if (response.status === 401 || response.status === 403) return { kind: "unavailable" };
    if (response.ok) {
      const payload: unknown = await response.json();
      if (isSchedule(payload, weekStart) && !signal?.aborted) {
        // Cookies can switch accounts in another tab while this page stays open.
        if (!matchesIdentity(payload, identity)) return { kind: "unavailable" };
        try {
          localStorage.setItem(key, JSON.stringify({ payload, updated_at: new Date().toISOString() }));
        } catch {
          // Browsers can deny storage access or run out of space.
        }
        return { kind: "live", payload };
      }
    }
  } catch {
    // A network or decoding failure can use the last successful response.
  }

  if (signal?.aborted) return { kind: "unavailable" };
  try {
    const entry: unknown = JSON.parse(localStorage.getItem(key) ?? "null");
    if (isRecord(entry) && isTimestamp(entry.updated_at) && isSchedule(entry.payload, weekStart)
      && matchesIdentity(entry.payload, identity)) {
      return { kind: "cached", payload: entry.payload, updatedAt: entry.updated_at };
    }
  } catch {
    // Unavailable or corrupt storage is equivalent to a cache miss.
  }
  return { kind: "unavailable" };
}
