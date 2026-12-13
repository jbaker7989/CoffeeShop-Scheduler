import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { createElement, isValidElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { attendancePath, correctPunch, decideUnscheduledApproval, recordPunch, timesheetPath } from "../app/attendance-api.ts";

const app = new URL("../app/", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier === "next/navigation") {
        return { url: "data:text/javascript,export const useRouter=()=>({refresh(){}})", shortCircuit: true };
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

const { ClockControls } = await import("../app/(employee)/clock/clock-controls.tsx");
const { TimesheetDetails } = await import("../app/(employee)/timesheet/timesheet-details.tsx");
const { BoardDetails } = await import("../app/(manager)/attendance/board-details.tsx");
const { AttendanceTable } = await import("../app/attendance-table.tsx");

// React elements are serializable server-rendered slots; their component types
// are references, while their props must not contain ordinary functions.
function assertSerializableProps(value: unknown, path = "props"): void {
  assert.notEqual(typeof value, "function", `${path} must not contain a function`);
  if (isValidElement(value)) {
    assertSerializableProps(value.props, `${path}.props`);
  } else if (value && typeof value === "object") {
    for (const [key, child] of Object.entries(value)) {
      assertSerializableProps(child, `${path}.${key}`);
    }
  }
}

const today = "2027-04-05";
const timezone = "America/New_York";
const punch = {
  id: "punch-a", employee_id: 11, shift_id: "shift-a", kind: "clock_in" as const,
  punched_at: "2027-04-06T02:10:00Z", corrected_from: null, correction_note: null,
};
const unscheduled = { ...punch, id: "punch-b", shift_id: null };
const row = {
  employee_id: 11, day: today, location_id: 3, scheduled_minutes: 480, actual_minutes: 450,
  variance_minutes: -30, late_minutes: 10, early_leave_minutes: 20, overtime_minutes: 0,
  incomplete: false, unscheduled: false, punches: [punch],
};
const clock = {
  today, timezone, week: today, rows: [row], today_punches: [punch, unscheduled],
  shifts: [{ shift_id: "shift-a", location_id: 3, start_at: "2027-04-06T02:00:00Z", end_at: "2027-04-06T10:00:00Z" }],
};

// spec: F73.ac5
// spec: F73.ac8
test("clock renders punch actions and local-time attendance with unscheduled status", () => {
  const markup = renderToStaticMarkup(createElement(ClockControls, { data: clock }));
  for (const label of ["Clock in", "Clock out", "Start break", "End break"]) {
    assert.match(markup, new RegExp(`<button[^>]*>${label}</button>`));
  }
  assert.match(markup, /Today’s punches/);
  assert.match(markup, /10:10.*PM EDT/);
  assert.match(markup, /Clock in · Unscheduled/);
  assert.match(markup, /<option value="shift-a" selected="">Store #3/);
});

// spec: F73.ac6
// spec: F73.ac7
test("timesheet renders the overnight business day and daily variance", () => {
  const markup = renderToStaticMarkup(createElement(TimesheetDetails, { timesheet: clock }));
  assert.match(markup, /2027-04-05/);
  assert.match(markup, /Store #3.*8h 0m.*7h 30m.*-30m.*Clock in/);
  assert.equal(timesheetPath(today), "/me/timesheet?week=2027-04-05");
});

// spec: F73.ac7
// spec: F73.ac9
test("manager board renders employee variance and the correction action for linked punches", () => {
  const board = {
    day: today, timezone, rows: [row, {
      ...row, location_id: null, unscheduled: true, incomplete: true, punches: [unscheduled],
    }],
    employees: [{ employee_id: 11, first_name: "Avery", last_name: "Test" }],
  };
  const markup = renderToStaticMarkup(createElement(BoardDetails, { board }));
  assert.match(markup, /Avery Test.*7h 30m/);
  assert.match(markup, /Unscheduled.*Incomplete punches/);
  assert.equal(markup.match(/Correct punch/g)?.length, 1);
  assert.match(markup, /Corrected timestamp with UTC offset/);
  assert.match(markup, /name="note"/);
  assert.equal(attendancePath(today, "3"), "/attendance?day=2027-04-05&store=3");
});

// spec: F73.ac7
// spec: F73.ac9
test("manager board sends serializable table props and preserves corrected punch details", () => {
  const board = {
    day: today, timezone,
    employees: [{ employee_id: 11, first_name: "Avery", last_name: "Test" }],
    rows: [row, { ...row, location_id: 99 }, { ...row, location_id: null }, {
      ...row, location_id: 4,
      punches: [{ ...punch, corrected_from: "original-punch", source: "system" as const }],
    }],
  };
  const element = BoardDetails({ board, stores: [{ location_id: 3, store_location: "Downtown" }] });
  const table = element.props.children.find((child: unknown) => isValidElement(child) && child.type === AttendanceTable);
  assert.ok(table, "BoardDetails must render the actual AttendanceTable");
  assertSerializableProps(table.props);
  const markup = renderToStaticMarkup(element);
  for (const label of ["Downtown", "Store #99", "Unassigned", "Clock in", "Corrected", "Auto Logout"]) {
    assert.ok(markup.includes(label), `missing ${label}`);
  }
  assert.match(markup, /10:10.*PM EDT/);
  assert.match(markup, /Avery Test.*7h 30m/);
});

// spec: F73.ac5
// spec: F73.ac9
test("punch and correction controls use same-origin scoped requests", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async (_path: string, init: RequestInit) => {
    assert.equal(init.method, "POST");
    assert.equal(init.credentials, "same-origin");
    return Response.json(punch);
  });
  await recordPunch("clock_in", "shift-a", "request-a");
  await recordPunch("clock_out", "", "request-b");
  await correctPunch(punch, "2027-04-05T22:10:00-04:00", "Clock verified");
  const args = request.mock.calls.map(({ arguments: [path, init] }) => [path, JSON.parse(String(init.body))]);
  assert.deepEqual(args, [
    ["/api/me/punch", { kind: "clock_in", shift_id: "shift-a", request_id: "request-a" }],
    ["/api/me/punch", { kind: "clock_out", shift_id: null, request_id: "request-b" }],
    ["/api/attendance/shift-a/correct", {
      employee_id: 11, punch_id: "punch-a", punched_at: "2027-04-05T22:10:00-04:00", note: "Clock verified",
    }],
  ]);
});

// spec: F73.ac10
// spec: F73.ac12
test("manager cover list shows who needs cover and why another request was resolved", async () => {
  const { CoverRequests } = await import("../app/(manager)/attendance/cover-requests.tsx");
  const request = {
    id: "request-a", employee_id: 11, first_name: "Avery", last_name: "Test",
    location_id: 3, start_at: "2027-04-06T02:00:00Z", status: "open" as const, resolution: null,
  };
  const markup = renderToStaticMarkup(createElement(CoverRequests, {
    data: {
      timezone, truncated: false, requests: [
        request,
        { ...request, id: "request-b", employee_id: 12, first_name: "Morgan",
          status: "resolved", resolution: "late_clock_in" },
      ],
    },
  }));
  assert.match(markup, /Avery Test.*Store #3.*Apr 5.*10:00.*PM EDT.*Cover needed/);
  assert.match(markup, /Morgan Test.*Resolved.*Late clock-in/);
});

// spec: F73.ac30
// spec: F73.ac31
// spec: F73.ac32
test("manager and employee render two session review labels within one aggregate row", () => {
  const sessions = [
    { clock_in_id: "in-a", clock_in: "2027-04-05T12:00:00Z", clock_out: "2027-04-05T20:00:00Z",
      recorded_minutes: 480, incomplete: false, approval_status: "pending" as const,
      review_label: "Pending review", review_origin: "unlinked" as const },
    { clock_in_id: "in-b", clock_in: "2027-04-06T02:00:00Z", clock_out: null,
      recorded_minutes: null, incomplete: true, approval_status: "rejected" as const,
      review_label: "Disputed", review_origin: "unlinked" as const },
  ];
  const reviewed = { ...row, unscheduled: true, actual_minutes: 480, sessions };
  const timesheet = { ...clock, rows: [reviewed] };
  for (const markup of [
    renderToStaticMarkup(createElement(TimesheetDetails, { timesheet })),
    renderToStaticMarkup(createElement(BoardDetails, { board: { day: today, timezone, rows: [reviewed], employees: [] } })),
  ]) {
    assert.match(markup, /Recorded time/);
    assert.match(markup, /8:00.*AM EDT.*Pending review.*8h 0m/);
    assert.match(markup, /10:00.*PM EDT.*Disputed.*Incomplete/);
    assert.match(markup, /data-clock-in-id="in-a"/);
    assert.match(markup, /data-clock-in-id="in-b"/);
  }
});

// spec: F73.ac32
test("legacy sessions show explicit missing approval without inventing a manager decision", () => {
  const legacy = { ...row, unscheduled: true, sessions: [{
    clock_in_id: "legacy", clock_in: punch.punched_at, clock_out: null, recorded_minutes: null,
    incomplete: true, approval_status: "no_record" as const, review_label: "No approval record",
    review_origin: "business_date_mismatch" as const,
  }] };
  const markup = renderToStaticMarkup(createElement(TimesheetDetails, { timesheet: { ...clock, rows: [legacy] } }));
  assert.match(markup, /No approval record/);
  assert.match(markup, /Business date mismatch/);
});

// spec: F73.ac33
test("lost response retries the same decision and scoped conflicts reconcile the recorded result", async (t) => {
  const recorded = { id: "request-a", status: "approved", decided_by: "actor-a", decided_at: punch.punched_at };
  let calls = 0;
  const request = t.mock.method(globalThis, "fetch", async () => {
    if (++calls === 1) throw new TypeError("Network response lost");
    return Response.json(recorded);
  });
  assert.deepEqual(await decideUnscheduledApproval("request-a", "approve"), recorded);
  assert.equal(request.mock.calls.length, 2);
  assert.deepEqual(request.mock.calls[0].arguments, request.mock.calls[1].arguments);
  calls = 0;
  request.mock.mockImplementation(async () => ++calls === 1
    ? Response.json({}, { status: 504 }) : Response.json(recorded));
  assert.deepEqual(await decideUnscheduledApproval("request-a", "approve"), recorded);
  assert.equal(calls, 2);
  request.mock.mockImplementation(async () => Response.json({ detail: { approval: recorded } }, { status: 409 }));
  assert.deepEqual(await decideUnscheduledApproval("request-a", "reject"), recorded);
  request.mock.mockImplementation(async () => Response.json({}, { status: 500 }));
  await assert.rejects(decideUnscheduledApproval("request-a", "approve"));
});
