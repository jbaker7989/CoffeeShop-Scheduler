import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { attendancePath, correctPunch, previewCorrection, fetchCorrectionChain, recordPunch, timesheetPath } from "../app/attendance-api.ts";

const app = new URL("../app/", import.meta.url).href;
const reactURL = import.meta.resolve("react");
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier === "react" && context.parentURL.endsWith("/correction-form.tsx")) {
        const source = `import {useState as real} from ${JSON.stringify(reactURL)};
          export function useState(initial) { return globalThis.__attendanceTestState ? globalThis.__attendanceTestState(initial) : real(initial); }`;
        return { url: `data:text/javascript,${encodeURIComponent(source)}`, shortCircuit: true };
      }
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
const { CorrectionForm } = await import("../app/(manager)/attendance/correction-form.tsx");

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

const previewResult = {
  original_timestamp: punch.punched_at, proposed_timestamp: "2027-04-05T22:15:00-04:00", timezone,
  date_movement: false, validation_message: null, review_revision: "review-a",
  projections: [{ day: today, location_id: 3,
    before: { scheduled_minutes: 480, actual_minutes: 480, variance_minutes: 0, incomplete: false },
    after: { scheduled_minutes: 480, actual_minutes: 465, variance_minutes: -15, incomplete: false } }],
};

function formHarness(t: { after: (callback: () => void) => void }) {
  const runtime = globalThis as typeof globalThis & { __attendanceTestState?: (initial: unknown) => unknown };
  const values: unknown[] = [];
  let index = 0;
  runtime.__attendanceTestState = (initial: unknown) => {
    const slot = index++;
    if (!(slot in values)) values[slot] = initial;
    return [values[slot], (value: unknown) => { values[slot] = value; }];
  };
  t.after(() => { delete runtime.__attendanceTestState; });
  function render() {
    index = 0;
    return CorrectionForm({ punch });
  }
  function nodes(node: ReactNode): ReactElement<Record<string, unknown>>[] {
    if (Array.isArray(node)) return node.flatMap(nodes);
    if (!isValidElement<Record<string, unknown>>(node)) return [];
    return [node, ...nodes(node.props.children as ReactNode)];
  }
  function find(type: string, name?: string) {
    const found = nodes(render()).find((node) => node.type === type && (!name || node.props.name === name || node.props.children === name));
    assert.ok(found, `Missing ${type}: ${name ?? ""}`);
    return found.props;
  }
  function change(name: string, value: string) {
    const field = find(name === "note" ? "textarea" : "input", name);
    (field.onChange as (event: object) => void)({ target: { value } });
  }
  return { render, find, change, nodes };
}

// spec: F73.ac17
// spec: F73.ac22
test("component Review performs no write and approval updates the before/after panel", async (t) => {
  const ui = formHarness(t);
  ui.change("punched_at", previewResult.proposed_timestamp);
  ui.change("note", "Clock verified");
  let finishReview: (response: Response) => void = () => {};
  const request = t.mock.method(globalThis, "fetch", async (path: string) => {
    if (path.endsWith("/preview")) return new Promise<Response>((resolve) => { finishReview = resolve; });
    return Response.json({ ...punch, id: "replacement-a", punched_at: previewResult.proposed_timestamp });
  });
  const pending = (ui.find("form").onSubmit as (event: object) => Promise<void>)({ preventDefault() {} });
  assert.equal(ui.find("input", "punched_at").disabled, true);
  assert.equal(request.mock.calls.length, 1);
  assert.match(String(request.mock.calls[0].arguments[0]), /\/preview$/);
  finishReview(Response.json(previewResult));
  await pending;
  assert.equal(ui.find("button", "Approve correction").disabled, false);
  await (ui.find("button", "Approve correction").onClick as () => Promise<void>)();
  assert.equal(request.mock.calls.length, 2);
  const markup = renderToStaticMarkup(ui.render());
  assert.match(markup, /Approved correction/);
  assert.match(markup, /8h 0m.*7h 45m/);
  assert.match(markup, /Correction saved/);
});

// spec: F73.ac20
// spec: F73.ac21
test("component stale approval retains input and requires the recalculated revision", async (t) => {
  const ui = formHarness(t);
  ui.change("punched_at", previewResult.proposed_timestamp);
  ui.change("note", "Clock verified");
  let previews = 0;
  const request = t.mock.method(globalThis, "fetch", async (path: string) => {
    if (path.endsWith("/preview")) return Response.json({ ...previewResult, review_revision: ++previews === 1 ? "review-a" : "review-b" });
    if (path.includes("?employee_id=")) return Response.json({ effective_punch: { ...punch, id: "current-a" }, chain: [punch] });
    return Response.json({ detail: { code: "attendance_changed", message: "Review current impact." } }, { status: 409 });
  });
  await (ui.find("form").onSubmit as (event: object) => Promise<void>)({ preventDefault() {} });
  await (ui.find("button", "Approve correction").onClick as () => Promise<void>)();
  assert.equal(previews, 2);
  assert.equal(ui.find("input", "punched_at").value, previewResult.proposed_timestamp);
  assert.equal(ui.find("textarea", "note").value, "Clock verified");
  assert.equal(request.mock.calls.length, 4);
  assert.match(String(request.mock.calls[2].arguments[0]), /correct\/punch-a\?employee_id=11/);
  await (ui.find("button", "Approve correction").onClick as () => Promise<void>)();
  const payload = JSON.parse(String(request.mock.calls[4].arguments[1]?.body));
  assert.equal(payload.review_revision, "review-b");
  assert.equal(payload.punch_id, "current-a");
  ui.change("note", "New reason");
  assert.equal(ui.nodes(ui.render()).some((node) => node.props.children === "Approve correction"), false);
});

// spec: F73.ac22
test("component timeout blocks another approval until the effective chain is read", async (t) => {
  const ui = formHarness(t);
  ui.change("note", "Clock verified");
  let recovered = false;
  const paths: string[] = [];
  t.mock.method(globalThis, "fetch", async (path: string) => {
    paths.push(path);
    if (path.endsWith("/preview")) return Response.json(previewResult);
    if (path.includes("?employee_id=")) {
      if (!recovered) throw new TypeError("Network unavailable");
      return Response.json({ effective_punch: punch, chain: [punch] });
    }
    throw new DOMException("Response lost", "TimeoutError");
  });
  await (ui.find("form").onSubmit as (event: object) => Promise<void>)({ preventDefault() {} });
  await (ui.find("button", "Approve correction").onClick as () => Promise<void>)();
  assert.equal(ui.nodes(ui.render()).some((node) => node.props.children === "Approve correction"), false);
  assert.match(renderToStaticMarkup(ui.render()), /Read current punch and review/);
  recovered = true;
  await (ui.find("form").onSubmit as (event: object) => Promise<void>)({ preventDefault() {} });
  assert.match(paths[3], /\?employee_id=11$/);
  assert.match(paths[4], /\/preview$/);
});

// spec: F73.ac19
// spec: F73.ac22
test("timeout recovery never confuses distinct microsecond timestamps", async (t) => {
  const ui = formHarness(t);
  ui.change("punched_at", "2027-04-06T02:15:00.000123Z");
  ui.change("note", "Clock verified");
  t.mock.method(globalThis, "fetch", async (path: string) => {
    if (path.endsWith("/preview")) return Response.json(previewResult);
    if (path.includes("?employee_id=")) return Response.json({
      effective_punch: { ...punch, id: "another-change", punched_at: "2027-04-06T02:15:00.000999Z", correction_note: "Clock verified" },
      chain: [punch],
    });
    throw new DOMException("Response lost", "TimeoutError");
  });
  await (ui.find("form").onSubmit as (event: object) => Promise<void>)({ preventDefault() {} });
  await (ui.find("button", "Approve correction").onClick as () => Promise<void>)();
  assert.doesNotMatch(renderToStaticMarkup(ui.render()), /Correction saved/);
  assert.match(renderToStaticMarkup(ui.render()), /Review the impact again/);
});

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
