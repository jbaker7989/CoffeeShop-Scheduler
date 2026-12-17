import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test, type TestContext } from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

// CS-117: render the real schedule and attendance pages against a mocked gateway and assert which
// reads each filter combination is allowed to issue. Synthetic stores/employees only.
const app = new URL("../app/", import.meta.url).href;
const reactURL = import.meta.resolve("react");
const navigation = `
  export function redirect(path) { const error = new Error(path); error.redirectTo = path; throw error; }
  export function unstable_rethrow(error) { if (error && error.redirectTo) throw error; }
  export const useRouter = () => ({ refresh() {}, push() {}, replace() {} });
  export const usePathname = () => "/";
`;
// The queue lane owns AttendanceQueuePanels; this lane only composes it, so it is stubbed here.
const queuePanels = `import { createElement } from ${JSON.stringify(reactURL)};
  export function AttendanceQueuePanels({ timezone }) {
    return createElement("div", { "data-queue-panels": timezone });
  }`;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier === "next/headers") return {
        url: "data:text/javascript,export async function headers() { return new Headers(globalThis.__cs117Headers); }",
        shortCircuit: true,
      };
      if (specifier === "next/navigation") {
        return { url: `data:text/javascript,${encodeURIComponent(navigation)}`, shortCircuit: true };
      }
      if (specifier === "./queue-panels") {
        return { url: `data:text/javascript,${encodeURIComponent(queuePanels)}`, shortCircuit: true };
      }
      if (specifier.startsWith(".")) {
        for (const extension of [".ts", ".tsx"]) {
          const candidate = new URL(specifier + extension, context.parentURL);
          if (existsSync(candidate)) return nextResolve(candidate.href, context);
        }
      }
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.startsWith(app) && url.endsWith(".tsx")) {
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
      });
      return { format: "module", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});

const { default: SchedulePage } = await import("../app/(manager)/schedule/page.tsx");
const attendanceModule = await import("../app/(manager)/attendance/page.tsx");
const { default: AttendancePage } = attendanceModule;

type Query = Record<string, string | string[] | undefined>;
type Handler = Response | (() => Response | Promise<Response>) | object;
const STORES = [
  { location_id: 2, store_location: "Harbor Kiosk" },
  { location_id: 1, store_location: "Main Street" },
];
const roster = (week = "2027-01-04") => ({
  schedule_id: null, status: null, row_version: null, week_start: week,
  timezone: "America/New_York", shifts: [], stations: [],
});
const board = { day: "2027-03-01", timezone: "America/Chicago", rows: [], employees: [] };
const cover = { requests: [], timezone: "America/Chicago", truncated: false };

function gateway(t: TestContext, overrides: Record<string, Handler> = {}, session = "/schedule") {
  globalThis.__cs117Headers = { "x-session-return": session, host: "acme.example.test" };
  t.after(() => { delete globalThis.__cs117Headers; });
  const routes: Record<string, Handler> = {
    "/me": { role: "manager", tenant_id: "00000000-0000-4000-8000-000000000117", user_id: "u-117" },
    "/stores": { stores: STORES },
    "/schedule": roster(),
    "/attendance": board,
    "/attendance/cover-requests": cover,
    ...overrides,
  };
  const calls: string[] = [];
  t.mock.method(globalThis, "fetch", async (url: string) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, "");
    calls.push(path);
    const route = path.replace(/^\/t\/[a-z0-9-]+/, "").split("?")[0];
    const handler = routes[route];
    if (handler === undefined) throw new Error(`unexpected gateway read ${path}`);
    if (handler instanceof Response) return handler.clone();
    if (typeof handler === "function") return (handler as () => Response | Promise<Response>)();
    return Response.json(handler);
  });
  return {
    calls,
    reads: (route: string) => calls.filter((path) => path.replace(/^\/t\/[a-z0-9-]+/, "").split("?")[0] === route),
  };
}

async function renderSchedule(query: Query) {
  return renderToStaticMarkup(await SchedulePage({ searchParams: Promise.resolve(query) }));
}
async function renderAttendance(query: Query) {
  return renderToStaticMarkup(await AttendancePage({ searchParams: Promise.resolve(query) }));
}

function selectOptions(markup: string, name: string) {
  const select = markup.match(new RegExp(`<select[^>]*name="${name}"[^>]*>(.*?)</select>`, "s"));
  assert.ok(select, `expected a ${name} select`);
  return [...select[1].matchAll(/<option[^>]*value="([^"]*)"/g)].map((match) => match[1]);
}
function hiddenValue(markup: string, name: string) {
  for (const [input] of markup.matchAll(/<input[^>]*>/g)) {
    if (input.includes('type="hidden"') && input.includes(`name="${name}"`)) return input.match(/value="([^"]*)"/)?.[1];
  }
  return undefined;
}
function inputValue(markup: string, name: string) {
  for (const [input] of markup.matchAll(/<input[^>]*>/g)) {
    if (!input.includes('type="hidden"') && input.includes(`name="${name}"`)) return input.match(/value="([^"]*)"/)?.[1] ?? "";
  }
  return undefined;
}
function fieldError(markup: string, id: string) {
  return markup.match(new RegExp(`<[^>]*id="${id}"[^>]*>(.*?)</`, "s"));
}
// A field-adjacent error is an alert and is linked from its control.
function assertFieldError(markup: string, id: string, pattern: RegExp) {
  const error = fieldError(markup, id);
  assert.ok(error, `expected #${id}`);
  assert.match(error[0], /role="alert"/);
  assert.match(error[1], pattern);
  assert.match(markup, new RegExp(`aria-describedby="${id}"`));
}
function assertNoAbsoluteFilterTargets(markup: string, page: string) {
  assert.doesNotMatch(markup, new RegExp(`(?:href|action)="/${page}`), "filter targets must stay relative for /t/<tenant>");
}

// ---- Schedule store -------------------------------------------------------------------------

// spec: F31.ac8 — a selectable store is accepted and read.
test("schedule reads a store that is in the tenant's selectable list", async (t) => {
  const gw = gateway(t);
  const markup = await renderSchedule({ location_id: "2" });
  assert.equal(gw.reads("/schedule").length, 1);
  assert.match(gw.reads("/schedule")[0], /location_id=2(&|$)/);
  assert.equal(fieldError(markup, "store-filter-error"), null);
});

// spec: F31.ac8 — unknown, retired, foreign, malformed and out-of-range stores never reach the roster.
for (const value of ["999", "0", "-1", "abc", " 1", "1 ", "1.0", "+1", "1e3", "2147483648", "-2147483649", "00000000001"]) {
  test(`schedule rejects store ${JSON.stringify(value)} with a permitted-store recovery`, async (t) => {
    const gw = gateway(t);
    const markup = await renderSchedule({ location_id: value, week_start: "2027-01-06" });
    assert.equal(gw.reads("/schedule").length, 0, "an invalid store must not issue a roster read");
    assertFieldError(markup, "store-filter-error", /store/i);
    assert.deepEqual(selectOptions(markup, "location_id").sort(), ["1", "2"]);
    assert.doesNotMatch(markup, /Unknown store/);
    assert.doesNotMatch(markup, /No schedule for this week/);
  });
}

// spec: F31.ac8 — an omitted store defaults to the first selectable store.
test("schedule without a store reads the lowest selectable store", async (t) => {
  const gw = gateway(t);
  await renderSchedule({});
  assert.match(gw.reads("/schedule")[0], /location_id=1(&|$)/);
  assert.doesNotMatch(gw.reads("/schedule")[0], /week_start=/, "absent week is left to the tenant-local backend default");
});

// ---- Attendance store -----------------------------------------------------------------------

// spec: F31.ac9 — a selectable attendance store is read; the form's own "All stores" choice is not an error.
test("attendance reads a selectable store and treats the All-stores choice as no filter", async (t) => {
  const gw = gateway(t, {}, "/attendance");
  let markup = await renderAttendance({ store: "2", day: "2027-03-01" });
  assert.match(gw.reads("/attendance")[0], /store=2/);
  assert.equal(fieldError(markup, "store-filter-error"), null);
  markup = await renderAttendance({ store: "" });
  assert.equal(gw.reads("/attendance")[1], "/attendance");
  assert.equal(fieldError(markup, "store-filter-error"), null);
});

// spec: F31.ac9 — invalid stores suppress only the board read; independent panels still render.
for (const value of ["999", "0", "-5", "junk", " 2", "2147483648", "  "]) {
  test(`attendance rejects store ${JSON.stringify(value)} and keeps independent panels`, async (t) => {
    const gw = gateway(t, {}, "/attendance");
    const markup = await renderAttendance({ store: value, day: "2027-03-01" });
    assert.equal(gw.reads("/attendance").length, 0, "an invalid store must not issue a board read");
    assert.equal(gw.reads("/attendance/cover-requests").length, 1);
    assertFieldError(markup, "store-filter-error", /store/i);
    assert.deepEqual(selectOptions(markup, "store"), ["", "1", "2"]);
    assert.match(markup, /No-show cover requests/);
    assert.match(markup, /data-queue-panels=/);
    assert.doesNotMatch(markup, /No attendance for this period/);
  });
}

// spec: F31.ac9 — queue panels load in the browser; the server does not pre-fetch or pass their arrays.
test("attendance delegates approval and auto-logout queues to the queue panel loader", async (t) => {
  const gw = gateway(t, {}, "/attendance");
  const markup = await renderAttendance({});
  assert.ok(!gw.calls.some((path) => /unscheduled-approvals|auto-logout/.test(path)));
  assert.match(markup, /data-queue-panels="America\/Chicago"/);
});

// spec: F31.ac9 — the attendance route is declared blocking: its per-request session and gateway
// reads run outside Suspense, as on the schedule page and manager layout (BUG-117).
test("attendance page opts out of instant-navigation validation like the schedule page", async () => {
  const { instant: scheduleInstant } = await import("../app/(manager)/schedule/page.tsx");
  assert.equal(scheduleInstant, false);
  assert.equal(attendanceModule.instant, false);
});

// spec: F31.ac9 — an attendance store cannot be verified when the store lookup fails, so the board is not read.
test("attendance with a store filter and a failed store lookup does not read the board", async (t) => {
  const gw = gateway(t, { "/stores": () => new Response("{}", { status: 500 }) }, "/attendance");
  const markup = await renderAttendance({ store: "2" });
  assert.equal(gw.reads("/attendance").length, 0);
  assert.match(markup, /id="stores-error"[^>]*role="alert"|role="alert"[^>]*id="stores-error"/);
  assert.match(markup, /No-show cover requests/);
});

// ---- Dates ----------------------------------------------------------------------------------

const invalidDates = [
  "2027-02-29", "2027-13-01", "2027-04-31", "2027-00-10", "0001-06-04", "9999-01-04",
  "2027-01-04T00:00:00Z", "20270104", " 2027-01-04", "2027-1-4", "+02027-01-04",
];

// spec: F31.ac10 — impossible, overflow, out-of-range and timestamp week inputs are field errors.
for (const value of [...invalidDates, "0002-01-01", "0002-01-06"]) {
  test(`schedule rejects week_start ${JSON.stringify(value)} next to the week field`, async (t) => {
    const gw = gateway(t);
    const markup = await renderSchedule({ location_id: "2", week_start: value });
    assert.equal(gw.reads("/schedule").length, 0, "an invalid week must not issue a roster read");
    assertFieldError(markup, "week-filter-error", /date|week/i);
    assert.equal(fieldError(markup, "store-filter-error"), null);
    assert.equal(inputValue(markup, "week_start"), "", "the invalid value is not carried into recovery");
  });
}

// spec: F31.ac10 — leap days and the gateway's year bounds are accepted and normalized to Monday.
for (const [value, monday] of [
  ["2028-02-29", "2028-02-28"], ["0002-01-07", "0002-01-07"], ["0002-01-09", "0002-01-07"],
  ["9998-12-31", "9998-12-28"], ["2027-01-10", "2027-01-04"],
]) {
  test(`schedule accepts week_start ${value} as the week of ${monday}`, async (t) => {
    const gw = gateway(t, { "/schedule": roster(monday) });
    const markup = await renderSchedule({ location_id: "1", week_start: value });
    assert.match(gw.reads("/schedule")[0], new RegExp(`week_start=${monday}(&|$)`));
    assert.equal(fieldError(markup, "week-filter-error"), null);
  });
}

// spec: F31.ac10 — week navigation never offers a week outside the gateway's date bounds.
test("schedule omits Previous/Next links that would leave the supported years", async (t) => {
  gateway(t, { "/schedule": roster("0002-01-07") });
  let markup = await renderSchedule({ location_id: "1", week_start: "0002-01-07" });
  assert.doesNotMatch(markup, />Previous week</);
  assert.match(markup, />Next week</);
  t.mock.restoreAll();
  gateway(t, { "/schedule": roster("9998-12-28") });
  markup = await renderSchedule({ location_id: "1", week_start: "9998-12-28" });
  assert.match(markup, />Previous week</);
  assert.doesNotMatch(markup, />Next week</);
});

// spec: F31.ac10 — attendance dates use the same strict calendar validation.
for (const value of [...invalidDates, "2027-02-30"]) {
  test(`attendance rejects day ${JSON.stringify(value)} without reading the board`, async (t) => {
    const gw = gateway(t, {}, "/attendance");
    const markup = await renderAttendance({ day: value, store: "1" });
    assert.equal(gw.reads("/attendance").length, 0);
    assertFieldError(markup, "day-filter-error", /date|day/i);
    assert.equal(inputValue(markup, "day"), "");
    assert.match(markup, /No-show cover requests/);
  });
}

// spec: F31.ac10 — leap day and boundary days are valid attendance days.
for (const value of ["2028-02-29", "0002-01-01", "9998-12-31"]) {
  test(`attendance accepts day ${value}`, async (t) => {
    const gw = gateway(t, { "/attendance": { ...board, day: value } }, "/attendance");
    const markup = await renderAttendance({ day: value });
    assert.equal(gw.reads("/attendance")[0], `/attendance?day=${value}`);
    assert.equal(fieldError(markup, "day-filter-error"), null);
  });
}

// ---- Companion filters and tenant routing ---------------------------------------------------

// spec: F31.ac11 — correcting the store keeps the valid week, role and status.
test("schedule store recovery carries the normalized week and role/status filters", async (t) => {
  gateway(t);
  const markup = await renderSchedule({ location_id: "999", week_start: "2027-01-06", role: "Barista", status: "published" });
  assert.equal(hiddenValue(markup, "week_start"), "2027-01-04");
  assert.match(markup, /<select[^>]*name="role"[^>]*>.*?<option[^>]*selected=""[^>]*>Barista</s);
  assert.match(markup, /<option value="published" selected="">/);
  assertNoAbsoluteFilterTargets(markup, "schedule");
});

// spec: F31.ac11 — correcting the week keeps the valid store selected.
test("schedule week recovery keeps the valid store selected", async (t) => {
  gateway(t);
  const markup = await renderSchedule({ location_id: "2", week_start: "2027-02-30", role: "Shift Lead" });
  assert.match(markup, /<select[^>]*name="location_id"[^>]*>.*?<option value="2" selected="">/s);
  assert.equal(hiddenValue(markup, "week_start"), undefined);
  assert.match(markup, /<option[^>]*selected=""[^>]*>Shift Lead</);
});

// spec: F31.ac11 — attendance recovery keeps the valid companion field.
test("attendance recovery keeps the valid day or store", async (t) => {
  gateway(t, {}, "/attendance");
  let markup = await renderAttendance({ store: "999", day: "2027-03-01" });
  assert.equal(inputValue(markup, "day"), "2027-03-01");
  markup = await renderAttendance({ store: "2", day: "2027-02-29" });
  assert.match(markup, /<select[^>]*name="store"[^>]*>.*?<option value="2" selected="">/s);
  assertNoAbsoluteFilterTargets(markup, "attendance");
});

// spec: F31.ac11 — the tenant path prefix survives recovery, navigation and gateway reads.
test("schedule filters and week links stay on the tenant-prefixed path", async (t) => {
  const gw = gateway(t, {}, "/t/acme/schedule?location_id=2");
  let markup = await renderSchedule({ location_id: "2", week_start: "2027-01-04", status: "published" });
  assert.ok(gw.calls.every((path) => path.startsWith("/t/acme/")));
  assertNoAbsoluteFilterTargets(markup, "schedule");
  assert.match(markup, /href="\?location_id=2&amp;week_start=2026-12-28&amp;status=published"/);
  markup = await renderSchedule({ location_id: "77" });
  assertNoAbsoluteFilterTargets(markup, "schedule");
});

// ---- Duplicate and empty fields -------------------------------------------------------------

// spec: F31.ac12 — repeated or empty supplied fields are invalid, never "first wins" or a silent default.
for (const [query, id] of [
  [{ location_id: ["1", "2"] }, "store-filter-error"],
  [{ location_id: ["1", "1"] }, "store-filter-error"],
  [{ location_id: "" }, "store-filter-error"],
  [{ location_id: "1", week_start: ["2027-01-04", "2027-01-11"] }, "week-filter-error"],
  [{ location_id: "1", week_start: "" }, "week-filter-error"],
] as [Query, string][]) {
  test(`schedule rejects ${JSON.stringify(query)}`, async (t) => {
    const gw = gateway(t);
    const markup = await renderSchedule(query);
    assert.equal(gw.reads("/schedule").length, 0);
    assertFieldError(markup, id, /./);
  });
}

// spec: F31.ac12 — repeated attendance fields and an empty day are invalid.
for (const [query, id] of [
  [{ store: ["1", "2"] }, "store-filter-error"],
  [{ store: ["", ""] }, "store-filter-error"],
  [{ day: ["2027-03-01", "2027-03-02"] }, "day-filter-error"],
  [{ day: "" }, "day-filter-error"],
] as [Query, string][]) {
  test(`attendance rejects ${JSON.stringify(query)}`, async (t) => {
    const gw = gateway(t, {}, "/attendance");
    const markup = await renderAttendance(query);
    assert.equal(gw.reads("/attendance").length, 0);
    assertFieldError(markup, id, /./);
  });
}

// ---- Genuine empty results ------------------------------------------------------------------

// spec: F31.ac13 — a valid store and week with no roster is an ordinary empty result.
test("schedule keeps the genuine empty state for a valid query", async (t) => {
  gateway(t);
  const markup = await renderSchedule({ location_id: "2", week_start: "2027-01-04" });
  assert.match(markup, /No schedule for this week\./);
  assert.doesNotMatch(markup, /role="alert"/);
});

// spec: F31.ac13 — a valid store and day with no rows is an ordinary empty result.
test("attendance keeps the genuine empty state for a valid query", async (t) => {
  gateway(t, {}, "/attendance");
  const markup = await renderAttendance({ store: "1", day: "2027-03-01" });
  assert.match(markup, /No attendance for this period\./);
  assert.doesNotMatch(markup, /role="alert"/);
});

// ---- No stores and store lookup failures ----------------------------------------------------

// spec: F31.ac14 — zero selectable stores is explicit, and no roster is requested.
test("schedule reports a tenant without selectable stores", async (t) => {
  const gw = gateway(t, { "/stores": { stores: [] } });
  const markup = await renderSchedule({});
  assert.equal(gw.reads("/schedule").length, 0);
  assert.match(markup, /id="no-stores"/);
  assert.match(markup, /No stores are available/);
  assert.doesNotMatch(markup, /No schedule for this week/);
});

// spec: F31.ac14 — attendance without stores is explicit; an all-stores board can still load.
test("attendance reports a tenant without selectable stores", async (t) => {
  const gw = gateway(t, { "/stores": { stores: [] } }, "/attendance");
  let markup = await renderAttendance({});
  assert.match(markup, /id="no-stores"/);
  assert.equal(gw.reads("/attendance").length, 1);
  markup = await renderAttendance({ store: "1" });
  assert.equal(gw.reads("/attendance").length, 1, "no store can be selected, so store=1 is not read");
  assertFieldError(markup, "store-filter-error", /store/i);
});

// spec: F31.ac14 — forbidden, failed and malformed store lookups are errors, never "no stores".
for (const [label, handler] of [
  ["403", () => Response.json({ detail: "forbidden" }, { status: 403 })],
  ["500", () => new Response("oops", { status: 500 })],
  ["network rejection", () => Promise.reject(new TypeError("fetch failed"))],
  ["invalid JSON", () => new Response("{", { status: 200, headers: { "Content-Type": "application/json" } })],
  ["missing stores", () => Response.json({})],
  ["non-array stores", () => Response.json({ stores: "1,2" })],
  ["malformed row", () => Response.json({ stores: [{ location_id: "1", store_location: "Main" }] })],
  ["non-integer id", () => Response.json({ stores: [{ location_id: 1.5, store_location: "Main" }] })],
] as [string, () => Response | Promise<Response>][]) {
  test(`schedule treats a ${label} store lookup as a failure`, async (t) => {
    const gw = gateway(t, { "/stores": handler });
    const markup = await renderSchedule({ location_id: "1" });
    assert.equal(gw.reads("/schedule").length, 0);
    assert.match(markup, /id="stores-error"/);
    assert.match(markup, /role="alert"/);
    assert.doesNotMatch(markup, /No stores are available/);
    assert.doesNotMatch(markup, /No schedule for this week/);
  });

  test(`attendance treats a ${label} store lookup as a failure and keeps the all-stores board`, async (t) => {
    const gw = gateway(t, { "/stores": handler }, "/attendance");
    const markup = await renderAttendance({ day: "2027-03-01" });
    assert.equal(gw.reads("/attendance").length, 1);
    assert.match(markup, /id="stores-error"/);
    assert.doesNotMatch(markup, /No stores are available/);
    assert.match(markup, /No-show cover requests/);
  });
}

// spec: F31.ac14 — attendance reads are independent: one rejected read does not hide its siblings.
test("attendance keeps cover requests when the board read rejects, and vice versa", async (t) => {
  gateway(t, { "/attendance": () => Promise.reject(new TypeError("fetch failed")) }, "/attendance");
  let markup = await renderAttendance({ day: "2027-03-01" });
  assert.match(markup, /Unable to load attendance\./);
  assert.match(markup, /No-show cover requests/);
  t.mock.restoreAll();
  gateway(t, {
    "/attendance/cover-requests": () => Promise.reject(new TypeError("fetch failed")),
    "/attendance": () => new Response("not json", { status: 200 }),
  }, "/attendance");
  markup = await renderAttendance({ day: "2027-03-01" });
  assert.match(markup, /Unable to load cover requests\./);
  assert.match(markup, /Unable to load attendance\./);
  assert.match(markup, /data-queue-panels=/);
});

// spec: F31.ac14 — a session expiry is still a redirect, not a swallowed panel error.
test("attendance rethrows the session-refresh redirect from an independent read", async (t) => {
  gateway(t, { "/attendance/cover-requests": () => new Response(null, { status: 401 }) }, "/attendance");
  await assert.rejects(renderAttendance({}), (error: Error & { redirectTo?: string }) => {
    assert.ok(error.redirectTo);
    return true;
  });
});

declare global {
  var __cs117Headers: Record<string, string> | undefined;
}
