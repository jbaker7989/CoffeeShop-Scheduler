import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { attendancePath, correctPunch, previewCorrection, fetchCorrectionChain, recordPunch, timesheetPath } from "../app/attendance-api.ts";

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
  await correctPunch(punch, "2027-04-05T22:10:00-04:00", "Clock verified", "review-a");
  const args = request.mock.calls.map(({ arguments: [path, init] }) => [path, JSON.parse(String(init.body))]);
  assert.deepEqual(args, [
    ["/api/me/punch", { kind: "clock_in", shift_id: "shift-a", request_id: "request-a" }],
    ["/api/me/punch", { kind: "clock_out", shift_id: null, request_id: "request-b" }],
    ["/api/attendance/shift-a/correct", {
      employee_id: 11, punch_id: "punch-a", punched_at: "2027-04-05T22:10:00-04:00", note: "Clock verified",
      review_revision: "review-a",
    }],
  ]);
});

// spec: F73.ac17
// spec: F73.ac21
test("review is a separate read-only request and approval carries its revision", async (t) => {
  const result = {
    original_timestamp: punch.punched_at, proposed_timestamp: "2027-04-05T22:15:00-04:00",
    timezone, date_movement: false, validation_message: null, review_revision: "review-a",
    projections: [{ day: today, location_id: 3,
      before: { scheduled_minutes: 480, actual_minutes: 480, variance_minutes: 0, incomplete: false },
      after: { scheduled_minutes: 480, actual_minutes: 465, variance_minutes: -15, incomplete: false } }],
  };
  const request = t.mock.method(globalThis, "fetch", async () => Response.json(result));
  const reviewed = await previewCorrection(punch, result.proposed_timestamp, "Verified clock");
  assert.equal(request.mock.calls.length, 1);
  assert.match(String(request.mock.calls[0].arguments[0]), /correct\/preview$/);
  const { CorrectionReview } = await import("../app/(manager)/attendance/correction-form.tsx");
  const markup = renderToStaticMarkup(createElement(CorrectionReview, { preview: reviewed, approved: false }));
  assert.match(markup, /10:15.*PM/);
  assert.match(markup, /Store #3/);
  assert.match(markup, /2027-04-05/);
  assert.match(markup, /8h 0m.*7h 45m/);
  assert.match(markup, /0m.*-15m/);
  await correctPunch(punch, result.proposed_timestamp, "Verified clock", reviewed.review_revision);
  assert.equal(request.mock.calls.length, 2);
  assert.match(renderToStaticMarkup(createElement(CorrectionReview, { preview: reviewed, approved: true })), /Approved/);
});

// spec: F73.ac22
test("lost response recovery reads the chain and structured conflicts preserve recovery code", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async () => Response.json({ effective_punch: punch, chain: [punch] }));
  assert.equal((await fetchCorrectionChain(punch)).effective_punch.id, punch.id);
  assert.match(String(request.mock.calls[0].arguments[0]), /correct\/punch-a\?employee_id=11$/);
  assert.equal(request.mock.calls[0].arguments[1]?.method ?? "GET", "GET");
  request.mock.mockImplementation(async () => Response.json({ detail: {
    code: "attendance_changed", message: "Attendance changed. Review again.",
  } }, { status: 409 }));
  await assert.rejects(correctPunch(punch, punch.punched_at, "Verified clock", "review-a"),
    (error: Error & { code?: string }) => error.code === "attendance_changed" && /Review again/.test(error.message));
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
