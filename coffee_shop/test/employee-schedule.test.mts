import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test, type TestContext } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

// The app uses JSX and extensionless imports. Compile just its modules for the Node test runner.
const app = new URL("../app/", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app) && specifier.startsWith(".") && !/\.tsx?$/.test(specifier)) {
      return nextResolve(`${specifier}.ts`, context);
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

const { readSchedule, resolveScheduleWeek, scheduleCacheKey, currentScheduleWeek } = await import(
  "../app/(employee)/me/schedule/schedule-api.ts"
);
const { ScheduleWeek } = await import("../app/(employee)/me/schedule/schedule-week.tsx");

const week = "2027-01-04";
// spec: F75.ac4 — a newly awarded shift opens its published week from the claim.
test("opens the requested Monday and falls back safely for malformed weeks", () => {
  const now = new Date("2027-01-04T01:00:00Z");
  assert.equal(resolveScheduleWeek("2027-01-18", "America/New_York", now), "2027-01-18");
  for (const invalid of [undefined, ["2027-01-18"], "2027-01-19", "2027-02-29", "2027-14-01"]) {
    assert.equal(resolveScheduleWeek(invalid, "America/New_York", now), "2026-12-28");
  }
});

const identity = { tenantId: "tenant-a", employeeId: 11 };
const payload = {
  tenant_id: identity.tenantId,
  employee_id: identity.employeeId,
  week_start: week,
  timezone: "America/Los_Angeles",
  shifts: [{
    shift_id: "shift-1", location_id: 17, date: week, role: "Barista", station_id: "Espresso",
    start_at: "2027-01-05T01:00:00Z", end_at: "2027-01-05T08:30:00Z", is_meal_break_covered: true,
  }],
};

function render(result: Awaited<ReturnType<typeof readSchedule>>) {
  return renderToStaticMarkup(createElement(ScheduleWeek, { weekStart: week, result }));
}

function mockStorage(t: TestContext) {
  const values = new Map<string, string>();
  const previous = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => values.set(key, value),
    },
  });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "localStorage", previous);
    else Reflect.deleteProperty(globalThis, "localStorage");
  });
  return values;
}

// spec: F71.ac12 — live tenant-local shifts render and persist under the scoped week key.
test("renders a live employee week using the tenant timezone", async (t) => {
  const values = mockStorage(t);
  t.mock.method(globalThis, "fetch", async (url: string, init: RequestInit) => {
    assert.equal(url, "/api/me/schedule?week_start=2027-01-04");
    assert.equal(init.credentials, "same-origin");
    return Response.json(payload);
  });

  const markup = render(await readSchedule(identity, week));
  assert.match(markup, /Mon, Jan 4/);
  assert.match(markup, /17:00–00:30 \(2027-01-05\)/);
  assert.match(markup, /Store #17/);
  assert.match(markup, /Barista.*Espresso.*Meal break covered/);
  assert.doesNotMatch(markup, /Showing cached/);
  assert.deepEqual(JSON.parse(values.get(scheduleCacheKey(identity, week))!).payload, payload);
  assert.equal(currentScheduleWeek("America/Los_Angeles", new Date("2027-01-04T01:00:00Z")), "2026-12-28");
});

// spec: F71.ac12 — offline fetches render the last successful week and its timestamp.
test("falls back only to the matching tenant, employee and week", async (t) => {
  mockStorage(t);
  let offline = false;
  t.mock.method(globalThis, "fetch", async () => {
    if (offline) throw new TypeError("offline");
    return Response.json(payload);
  });
  await readSchedule(identity, week);
  offline = true;
  const markup = render(await readSchedule(identity, week));
  assert.match(markup, /Showing cached schedule\. Last updated <time/);
  assert.match(markup, /Barista/);
  assert.equal((await readSchedule({ ...identity, tenantId: "tenant-b" }, week)).kind, "unavailable");
  assert.equal((await readSchedule({ ...identity, employeeId: 12 }, week)).kind, "unavailable");
  assert.equal((await readSchedule(identity, "2027-01-11")).kind, "unavailable");
});

// spec: F71.ac12 — malformed or unavailable browser storage renders an empty week.
test("handles corrupt and inaccessible cache entries", async (t) => {
  const values = mockStorage(t);
  let online = false;
  t.mock.method(globalThis, "fetch", async () => online ? Response.json(payload) : new Response(null, { status: 503 }));
  const key = scheduleCacheKey(identity, week);
  for (const value of ["{", JSON.stringify({ updated_at: payload.shifts[0].start_at, payload: {
    ...payload, shifts: [null],
  } })]) {
    values.set(key, value);
    const markup = render(await readSchedule(identity, week));
    assert.equal(markup.match(/No shifts/g)?.length, 7);
    assert.doesNotMatch(markup, /Showing cached/);
  }
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    get() { throw new Error("blocked"); },
  });
  assert.match(render(await readSchedule(identity, week)), /No shifts/);
  online = true;
  assert.match(render(await readSchedule(identity, week)), /Barista/);
});

// spec: F71.ac10 — an explicit access denial must not render cached shifts.
test("fails closed when the server denies access", async (t) => {
  mockStorage(t);
  let status = 200;
  t.mock.method(globalThis, "fetch", async () => Response.json(payload, { status }));
  await readSchedule(identity, week);
  for (status of [401, 403]) {
    const markup = render(await readSchedule(identity, week));
    assert.doesNotMatch(markup, /Barista|Showing cached/);
  }
});

// spec: F71.ac10 — a session change in another tab cannot write another employee's shifts to this cache.
test("rejects a schedule for a different session identity", async (t) => {
  const values = mockStorage(t);
  t.mock.method(globalThis, "fetch", async () => Response.json({ ...payload, employee_id: 12 }));
  const markup = render(await readSchedule(identity, week));
  assert.doesNotMatch(markup, /Barista|Showing cached/);
  assert.equal(values.size, 0);
});
