import { unstable_rethrow } from "next/navigation";
import { weekStartFor } from "./schedule/grid";

// CS-117: one parser for the schedule and attendance URL filters. It decides which gateway reads are
// safe to issue; the gateway (and requireArea) remain the authority for what the caller may see.

export type SearchParams = Record<string, string | string[] | undefined>;
export type Store = { location_id: number; store_location: string | null };
export type Field<T> =
  | { state: "absent" }
  | { state: "valid"; value: T }
  | { state: "invalid"; message: string }
  // The value is well-formed but membership cannot be checked because /stores failed.
  | { state: "unverified" };

// Gateway bounds: /attendance and /schedule accept years 0002–9998 and int4 store IDs.
export const MIN_DATE = "0002-01-01";
export const MAX_DATE = "9998-12-31";
const INT4_MIN = -(2 ** 31);
const INT4_MAX = 2 ** 31 - 1;

type Raw = { state: "absent" } | { state: "value"; value: string } | { state: "invalid"; message: string };

// Next passes a repeated query field as an array. A repeated filter is ambiguous, so it is invalid
// rather than "first wins" or silently absent.
function single(query: SearchParams, name: string, label: string): Raw {
  const raw = query[name];
  if (raw === undefined) return { state: "absent" };
  if (Array.isArray(raw)) return { state: "invalid", message: `This link repeats the ${label} filter. Choose one ${label}.` };
  return { state: "value", value: raw };
}

export function parseStore(
  query: SearchParams, name: string, stores: Store[] | null, { emptyMeansAll = false } = {},
): Field<number> {
  const raw = single(query, name, "store");
  if (raw.state !== "value") return raw;
  // Attendance's own "All stores" option submits an empty value; anywhere else empty is not a store.
  if (raw.value === "" && emptyMeansAll) return { state: "absent" };
  if (raw.value.trim() === "") return { state: "invalid", message: "Choose a store." };
  const id = /^-?\d{1,10}$/.test(raw.value) ? Number(raw.value) : NaN;
  if (!Number.isInteger(id) || id < INT4_MIN || id > INT4_MAX) {
    return { state: "invalid", message: "The store in this link is not a valid store ID. Choose one of your stores." };
  }
  if (!stores) return { state: "unverified" };
  // Unknown, retired and other-tenant IDs are all simply absent from the tenant's selectable list.
  if (!stores.some((store) => store.location_id === id)) {
    return { state: "invalid", message: "The store in this link isn't available. Choose one of your stores." };
  }
  return { state: "valid", value: id };
}

export function isCalendarDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(+date) && date.toISOString().slice(0, 10) === value
    && value >= MIN_DATE && value <= MAX_DATE;
}

const dateMessage = `Enter a real calendar date between ${MIN_DATE} and ${MAX_DATE}.`;

export function parseDay(query: SearchParams, name: string): Field<string> {
  const raw = single(query, name, "date");
  if (raw.state !== "value") return raw;
  return isCalendarDate(raw.value) ? { state: "valid", value: raw.value } : { state: "invalid", message: dateMessage };
}

// A schedule date is normalized to its Monday. A Monday that spills before the supported range
// (0002-01-01 is a Tuesday) is out of range rather than clamped to a week the gateway rejects.
export function parseWeek(query: SearchParams, name: string): Field<string> {
  const day = parseDay(query, name);
  if (day.state !== "valid") return day;
  const monday = weekStartFor(day.value);
  return monday && isCalendarDate(monday)
    ? { state: "valid", value: monday }
    : { state: "invalid", message: `That week starts before ${MIN_DATE}. ${dateMessage}` };
}

export type StoreLookup = { ok: true; stores: Store[] } | { ok: false; message: string };

function isStore(row: unknown): row is Store {
  const store = row as Store;
  return typeof row === "object" && row !== null && Number.isInteger(store.location_id)
    && (typeof store.store_location === "string" || store.store_location === null);
}

// Forbidden, failed and malformed lookups are failures, never an empty "no stores" result.
export async function loadStores(read: (path: string) => Promise<Response>): Promise<StoreLookup> {
  try {
    const response = await read("/stores");
    if (response.status === 403) return { ok: false, message: "You don't have access to the store list." };
    if (!response.ok) return { ok: false, message: "Unable to load the store list." };
    const body = await response.json();
    if (!Array.isArray(body?.stores) || !body.stores.every(isStore)) {
      return { ok: false, message: "Unable to load the store list." };
    }
    return { ok: true, stores: [...body.stores as Store[]].sort((a, b) => a.location_id - b.location_id) };
  } catch (error) {
    unstable_rethrow(error);
    return { ok: false, message: "Unable to load the store list." };
  }
}

// Independent server reads settle separately so one rejection cannot cancel its siblings.
// Next control flow (session-refresh redirects) is rethrown, never shown as a panel error.
export async function settle<T>(load: () => Promise<T>): Promise<T | null> {
  try {
    return await load();
  } catch (error) {
    unstable_rethrow(error);
    return null;
  }
}

// Relative link to the current query, for a retry that keeps every supplied filter and the tenant path.
export function currentQueryHref(query: SearchParams): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    for (const item of value === undefined ? [] : Array.isArray(value) ? value : [value]) params.append(name, item);
  }
  return `?${params}`;
}
