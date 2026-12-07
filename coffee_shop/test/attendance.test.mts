import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import {
  AttendanceRequestError, attendancePath, correctPunch, decideUnscheduledApproval, previewCorrection, recordPunch,
  reviewLabels, timesheetPath,
} from "../app/attendance-api.ts";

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
const { CorrectionForm, CorrectionImpact, correctionReducer } = await import(
  "../app/(manager)/attendance/correction-form.tsx"
);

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
  assert.match(markup, /Review correction/);
  assert.doesNotMatch(markup, /Approve correction|Save correction/);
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
  await correctPunch(punch, "2027-04-05T22:10:00-04:00", "Clock verified", "c".repeat(64));
  const args = request.mock.calls.map(({ arguments: [path, init] }) => [path, JSON.parse(String(init.body))]);
  assert.deepEqual(args, [
    ["/api/me/punch", { kind: "clock_in", shift_id: "shift-a", request_id: "request-a" }],
    ["/api/me/punch", { kind: "clock_out", shift_id: null, request_id: "request-b" }],
    ["/api/attendance/shift-a/correct", {
      employee_id: 11, punch_id: "punch-a", punched_at: "2027-04-05T22:10:00-04:00", note: "Clock verified",
      revision: "c".repeat(64),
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

const projection = (actual: number | null, scheduled = 480) => ({
  scheduled_minutes: scheduled, actual_minutes: actual,
  variance_minutes: actual === null ? null : actual - scheduled, incomplete: false, unscheduled: false,
});
const preview = {
  punch_id: "punch-a", employee_id: 11, shift_id: "shift-a", kind: "clock_in" as const, timezone,
  original_punched_at: "2027-04-05T22:00:00-04:00", proposed_punched_at: "2027-04-05T22:15:00-04:00",
  date_moved: false, validation: null, revision: "c".repeat(64),
  rows: [{ business_date: today, location_id: 3, before: projection(480), after: projection(465) }],
};

// spec: F73.ac25
test("review requests the server preview without writing and approval sends the reviewed revision", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async () => Response.json(preview));
  assert.deepEqual(await previewCorrection(punch, "2027-04-05T22:15:00-04:00", "Badge reader lag"), preview);
  const [path, init] = request.mock.calls[0].arguments as [string, RequestInit];
  assert.equal(path, "/api/attendance/shift-a/correct/preview");
  assert.equal(init.method, "POST");
  assert.equal(init.credentials, "same-origin");
  assert.deepEqual(JSON.parse(String(init.body)), {
    employee_id: 11, punch_id: "punch-a", punched_at: "2027-04-05T22:15:00-04:00", note: "Badge reader lag",
  });
});

// spec: F73.ac25
test("coded conflicts and lost responses are distinguishable to the form", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json(
    { detail: { code: "attendance_changed", message: "Attendance changed. Review the correction again." } },
    { status: 409 },
  ));
  await assert.rejects(correctPunch(punch, preview.proposed_punched_at, "Lag", preview.revision), (error) => {
    assert.ok(error instanceof AttendanceRequestError);
    assert.equal(error.code, "attendance_changed");
    assert.equal(error.status, 409);
    assert.match(error.message, /Review the correction again/);
    return true;
  });
  t.mock.method(globalThis, "fetch", async () => { throw new TypeError("network down"); });
  await assert.rejects(correctPunch(punch, preview.proposed_punched_at, "Lag", preview.revision), (error) => {
    assert.ok(error instanceof AttendanceRequestError);
    assert.equal(error.code, "network");
    return true;
  });
});

// spec: F73.ac25
test("the impact panel shows local AM/PM times, the store day and actual and variance changes", () => {
  const props = { preview, storeName: (id: number | null) => `Store #${id}`, busy: false, onApprove() {} };
  const markup = renderToStaticMarkup(createElement(CorrectionImpact, props));
  assert.match(markup, /Before.*10:00\sPM EDT/);
  assert.match(markup, /After.*10:15\sPM EDT/);
  assert.match(markup, /2027-04-05.*Store #3/);
  assert.match(markup, /Actual.*8h 0m.*7h 45m/);
  assert.match(markup, /Variance.*0m.*-15m/);
  assert.match(markup, /<button[^>]*type="button"[^>]*>Approve correction<\/button>/);
  const busy = renderToStaticMarkup(createElement(CorrectionImpact, { ...props, busy: true }));
  assert.match(busy, /<button[^>]*disabled=""[^>]*>Approving…<\/button>/);

  const moved = renderToStaticMarkup(createElement(CorrectionImpact, { ...props, preview: {
    ...preview, date_moved: true, proposed_punched_at: "2027-04-06T00:10:00-04:00",
    rows: [
      { business_date: today, location_id: 3, before: projection(370), after: projection(null) },
      { business_date: "2027-04-06", location_id: 3, before: null,
        after: { ...projection(350, 0), unscheduled: true } },
    ],
  } }));
  assert.match(moved, /moves this session to another business date/i);
  assert.match(moved, /2027-04-05.*2027-04-06/);
  assert.match(moved, /No attendance row/);
});

// spec: F73.ac25
test("an invalid preview explains the problem and offers no approval", () => {
  const markup = renderToStaticMarkup(createElement(CorrectionImpact, {
    preview: { ...preview, revision: null, validation: {
      code: "invalid_punch_order", message: "The clock-in would come after the clock-out.",
    } },
    storeName: (id: number | null) => `Store #${id}`, busy: false, onApprove() {},
  }));
  assert.match(markup, /role="alert"[^>]*>The clock-in would come after the clock-out\./);
  assert.doesNotMatch(markup, /Approve correction/);
});

// spec: F73.ac25
test("a stale approval keeps the typed values and requires a fresh review; a lost response requires a reload", () => {
  const reviewed = {
    time: "2027-04-05T22:15:00-04:00", note: "Badge reader lag", preview, busy: true, notice: "", lost: false,
  };
  const stale = correctionReducer(reviewed, {
    type: "approveFailed", error: new AttendanceRequestError("Attendance changed.", 409, "attendance_changed"),
  });
  assert.equal(stale.preview, undefined);
  assert.equal(stale.busy, false);
  assert.deepEqual([stale.time, stale.note], [reviewed.time, reviewed.note]);
  assert.match(stale.notice, /review the correction again/i);

  const lost = correctionReducer(reviewed, {
    type: "approveFailed", error: new AttendanceRequestError("Network error", 0, "network"),
  });
  assert.equal(lost.lost, true);
  assert.equal(lost.preview, undefined);
  assert.match(lost.notice, /reload attendance/i);

  const edited = correctionReducer({ ...reviewed, busy: false }, { type: "edit", field: "time", value: "x" });
  assert.equal(edited.preview, undefined);
  assert.equal(edited.time, "x");
});

const session = (id: string, start: string, end: string | null, minutes: number | null, status?: string) => ({
  clock_in_id: id, clock_in_at: start, clock_out_at: end, recorded_minutes: minutes,
  incomplete: minutes === null, origin: status ? "unscheduled" : "scheduled",
  review: status ? { status, decided_at: null } : null,
});
const reviewedRow = {
  ...row, location_id: null, unscheduled: true, scheduled_minutes: 0, actual_minutes: 720, variance_minutes: 720,
  sessions: [
    session("in-a", "2027-04-05T12:00:00Z", "2027-04-05T20:00:00Z", 480, "rejected"),
    session("in-b", "2027-04-05T22:00:00Z", "2027-04-06T02:00:00Z", 240, "pending"),
    session("in-c", "2027-04-06T02:30:00Z", null, null, "none"),
  ],
};

// spec: F73.ac32
test("review labels never imply payability and the total is labelled recorded time", () => {
  assert.deepEqual(reviewLabels, {
    pending: "Pending review", approved: "Approved", rejected: "Disputed", none: "No approval record",
  });
  const markup = renderToStaticMarkup(createElement(BoardDetails, {
    board: { day: today, timezone, employees: [], rows: [reviewedRow] },
  }));
  assert.match(markup, /<th[^>]*>Recorded time<\/th>/);
  assert.doesNotMatch(markup, /<th[^>]*>Actual<\/th>/);
  assert.match(markup, /12h 0m/);
});

// spec: F73.ac26
// spec: F73.ac32
test("the manager board shows each unscheduled session with its own status and recorded minutes", () => {
  const markup = renderToStaticMarkup(createElement(BoardDetails, {
    board: { day: today, timezone, employees: [], rows: [reviewedRow] },
  }));
  assert.match(markup, /8:00\sAM EDT.*4:00\sPM EDT.*8h 0m recorded.*Disputed/);
  assert.match(markup, /6:00\sPM EDT.*10:00\sPM EDT.*4h 0m recorded.*Pending review/);
  assert.match(markup, /10:30\sPM EDT.*Incomplete.*No approval record/);
});

// spec: F73.ac28
// spec: F73.ac32
test("the employee timesheet shows the status of two sessions in one row", () => {
  const markup = renderToStaticMarkup(createElement(TimesheetDetails, {
    timesheet: { today, week: today, timezone, rows: [{
      ...reviewedRow, sessions: [
        session("in-a", "2027-04-05T12:00:00Z", "2027-04-05T20:00:00Z", 480, "approved"),
        session("in-b", "2027-04-05T22:00:00Z", "2027-04-06T02:00:00Z", 240, "pending"),
      ],
    }] },
  }));
  assert.match(markup, /<th[^>]*>Recorded time<\/th>/);
  assert.match(markup, /8h 0m recorded.*Approved.*4h 0m recorded.*Pending review/);
});

// spec: F73.ac32
test("a conflicting or lost decision surfaces a typed error for reconciliation", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({ detail: {
    code: "decision_conflict", message: "This request was already approved.",
    decision: { status: "approved", decided_at: "2027-04-06T13:00:00Z", decided_by: "manager-a" },
  } }, { status: 409 }));
  await assert.rejects(decideUnscheduledApproval("approval-a", "reject"), (error) => {
    assert.ok(error instanceof AttendanceRequestError);
    assert.equal(error.code, "decision_conflict");
    assert.match(error.message, /already approved/);
    return true;
  });
  t.mock.method(globalThis, "fetch", async () => { throw new TypeError("offline"); });
  await assert.rejects(decideUnscheduledApproval("approval-a", "approve"), (error) => {
    assert.ok(error instanceof AttendanceRequestError);
    assert.equal(error.code, "network");
    return true;
  });
});

// Collect the elements of a type from a server-rendered tree, expanding the table's row renderer.
function findElements(node: unknown, type: unknown, found: { props: Record<string, unknown> }[] = []) {
  if (Array.isArray(node)) {
    for (const child of node) findElements(child, type, found);
  } else if (node && typeof node === "object" && "props" in node) {
    const element = node as { type: unknown; props: Record<string, unknown> };
    if (element.type === type) found.push(element);
    findElements(element.props.children, type, found);
    if (typeof element.props.details === "function" && Array.isArray(element.props.rows)) {
      for (const item of element.props.rows) findElements((element.props.details as (row: unknown) => unknown)(item), type, found);
    }
  }
  return found;
}

function serializable(value: unknown): boolean {
  if (typeof value === "function" || typeof value === "symbol") return false;
  if (Array.isArray(value)) return value.every(serializable);
  if (value && typeof value === "object") return Object.values(value).every(serializable);
  return true;
}

// spec: F73.ac25 — BUG-105: server-rendered board passes only serializable props to the client form
test("the server board passes only serializable props to the client correction form", () => {
  const tree = BoardDetails({
    board: { day: today, timezone, employees: [], rows: [row] },
    stores: [{ location_id: 3, store_location: "Main Street" }],
  });
  const forms = findElements(tree, CorrectionForm);
  assert.equal(forms.length, 1);
  for (const form of forms) assert.ok(serializable(form.props), `non-serializable props: ${Object.keys(form.props)}`);
  assert.equal((form0(forms).storeNames as Record<string, string>)["3"], "Main Street");
});
const form0 = (forms: { props: Record<string, unknown> }[]) => forms[0].props;

// spec: F73.ac25 — the refreshed board keeps the approved correction's previous and effective times
test("the refreshed board shows a corrected punch's previous and effective time", () => {
  const corrected = { ...punch, id: "punch-z", corrected_from: "punch-a", correction_note: "Badge reader lag" };
  const markup = renderToStaticMarkup(createElement(BoardDetails, {
    board: { day: today, timezone, employees: [], rows: [{ ...row, punches: [corrected] }],
      previous_punch_times: { "punch-a": "2027-04-06T02:00:00Z" } },
  }));
  assert.match(markup, /Clock in · 10:10\sPM EDT(<[^>]+>)* · Corrected from 10:00\sPM EDT/);
  assert.match(markup, /Badge reader lag/);
});

// spec: F73.ac25 — a lost approval re-reads the punch before another write is offered
test("a lost approval offers a fresh check, not a blind retry", () => {
  const lost = { time: preview.proposed_punched_at, note: "Lag", busy: false, notice: "Lost", lost: true };
  const fresh = correctionReducer(lost, { type: "previewed", preview });
  assert.equal(fresh.lost, false);
  assert.equal(fresh.preview, preview);
  const done = correctionReducer({ ...lost, busy: true }, {
    type: "previewFailed", error: new AttendanceRequestError("Already corrected.", 409, "attendance_changed"),
  });
  assert.equal(done.lost, true);
  assert.equal(done.preview, undefined);
  assert.match(done.notice, /already corrected.*reload attendance/i);
  const pending = correctionReducer(lost, { type: "start" });
  assert.equal(pending.lost, true);
});
