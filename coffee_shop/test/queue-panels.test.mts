import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { deferred, elements, flush, mount, setRouter, text, type Call } from "./ui-harness.mts";

const { AttendanceQueuePanels } = await import("../app/(manager)/attendance/queue-panels.tsx");
const { UnscheduledApprovals } = await import("../app/(manager)/attendance/unscheduled-approvals.tsx");
const { AutoLogoutAlerts } = await import("../app/(manager)/attendance/auto-logout-alerts.tsx");
const { ApprovalQueue } = await import("../app/(manager)/time-off/approval-queue.tsx");

const APPROVALS = "/api/attendance/unscheduled-approvals";
const ALERTS = "/api/attendance/auto-logout-alerts";
const TIME_OFF = "/api/time-off?status_filter=requested";
const approval = {
  id: "appr-1", employee_id: 41, employee_name: "Sample Barista", manager_id: "mgr-1",
  punched_at: "2027-03-01T14:05:00Z", status: "pending", created_at: "2027-03-01T14:05:01Z",
};
const alert = {
  id: "alert-1", employee_id: 42, employee_name: "Sample Shift Lead", auto_logout_at: "2027-03-01T22:00:00Z",
  created_at: "2027-03-01T22:00:01Z", read_at: null,
};
const leave = {
  id: "leave-1", employee_id: 43, start_date: "2027-03-10", end_date: "2027-03-12", reason: "Synthetic trip",
  status: "requested",
};

type Responder = (call: Call) => Response | Promise<Response>;

function network(t: TestContext, routes: Record<string, Responder | Responder[]>) {
  const calls: Call[] = [];
  const counters = new Map<string, number>();
  t.mock.method(globalThis, "fetch", async (input: string | URL | Request, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push({ url, init });
    const route = routes[url] ?? routes[`${init?.method ?? "GET"} ${url}`];
    assert.ok(route, `unexpected fetch ${init?.method ?? "GET"} ${url}`);
    const seen = counters.get(url) ?? 0;
    counters.set(url, seen + 1);
    const responder = Array.isArray(route) ? route[Math.min(seen, route.length - 1)] : route;
    return responder({ url, init });
  });
  return { calls, count: (url: string) => calls.filter((call) => call.url === url).length };
}

const json = (body: unknown, status = 200) => () => Response.json(body, { status });
const raw = (body: string, status = 200) => () => new Response(body, { status, headers: { "content-type": "application/json" } });
const offline = () => { throw new TypeError("Failed to fetch"); };

function panels(t: TestContext, timezone = "America/Chicago") {
  const ui = mount(AttendanceQueuePanels, { timezone });
  t.after(() => ui.unmount());
  return ui;
}

function childProps(ui: ReturnType<typeof mount>, type: unknown) {
  return elements(ui.render()).find((element) => element.type === type)?.props as Record<string, unknown> | undefined;
}

// spec: F30.ac8 — a pending lookup renders loading, never an empty queue.
test("pending attendance lookups render loading for each panel", (t) => {
  const never = () => new Promise<Response>(() => {});
  network(t, { [APPROVALS]: never, [ALERTS]: never });
  const markup = panels(t).markup();
  assert.match(markup, /role="status"[^>]*>Loading unscheduled clock-in approvals/);
  assert.match(markup, /role="status"[^>]*>Loading auto-logout alerts/);
  assert.doesNotMatch(markup, /No pending requests|No auto-logouts recorded/);
  assert.match(markup, /Unscheduled clock-in approvals<\/h2>/);
  assert.match(markup, /Auto-logout alerts<\/h2>/);
});

// spec: F30.ac8 — the time-off queue starts in loading, not "No pending requests".
test("pending time-off lookup renders loading", (t) => {
  network(t, { [TIME_OFF]: () => new Promise<Response>(() => {}) });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  const markup = ui.markup();
  assert.match(markup, /role="status"[^>]*>Loading time-off requests/);
  assert.doesNotMatch(markup, /No pending requests/);
});

// spec: F30.ac9 — successful lookups render rows; only an empty success renders the empty message.
test("successful lookups render rows and empty successes render the empty message", async (t) => {
  const http = network(t, { [APPROVALS]: [json({ approvals: [approval] }), json({ approvals: [] })],
    [ALERTS]: [json({ alerts: [alert] }), json({ alerts: [] })] });
  const ui = panels(t);
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Sample Barista/);
  assert.match(markup, /Sample Shift Lead/);
  assert.match(markup, /CST/, "times use the supplied tenant timezone");
  assert.doesNotMatch(markup, /No pending requests|No auto-logouts recorded|Loading/);
  for (const call of http.calls) {
    assert.equal(call.init?.credentials, "same-origin");
    assert.equal(call.init?.cache, "no-store");
    assert.ok(call.init?.signal instanceof AbortSignal);
  }
  const empty = panels(t);
  await flush();
  const emptyMarkup = empty.markup();
  assert.match(emptyMarkup, /No pending requests\./);
  assert.match(emptyMarkup, /No auto-logouts recorded\./);
  assert.doesNotMatch(emptyMarkup, /role="alert"/);
});

// spec: F30.ac9 — time-off rows and empty success.
test("time-off queue renders rows, then a genuine empty success", async (t) => {
  network(t, { [TIME_OFF]: [json({ requests: [leave] }), json({ requests: [] })] });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  await flush();
  assert.match(ui.markup(), /Employee 43: 2027-03-10 – 2027-03-12.*Synthetic trip/);
  const empty = mount(ApprovalQueue, {});
  t.after(() => empty.unmount());
  await flush();
  assert.match(empty.markup(), /No pending requests\./);
});

// spec: F30.ac10 — 401 and 403 render an access/recovery message, not an empty queue.
test("authorization failures render access messages per panel", async (t) => {
  network(t, { [APPROVALS]: json({ detail: "expired" }, 401), [ALERTS]: json({ detail: "forbidden" }, 403),
    [TIME_OFF]: json({ detail: "forbidden" }, 403) });
  const ui = panels(t);
  await flush();
  const markup = ui.markup();
  assert.match(markup, /role="alert"[^>]*>Your session ended\. Sign in again to view unscheduled clock-in approvals\./);
  assert.match(markup, /role="alert"[^>]*>You do not have access to auto-logout alerts\./);
  assert.doesNotMatch(markup, /No pending requests|No auto-logouts recorded/);
  const queue = mount(ApprovalQueue, {});
  t.after(() => queue.unmount());
  await flush();
  assert.match(queue.markup(), /role="alert"[^>]*>You do not have access to time-off requests\./);
  assert.doesNotMatch(queue.markup(), /No pending requests/);
});

const failures: [string, Responder][] = [
  ["HTTP 500", json({ detail: "boom" }, 500)],
  ["HTTP 502 HTML", () => new Response("<html>bad gateway</html>", { status: 502 })],
  ["rejected fetch", offline],
  ["invalid JSON", raw("{not json")],
  ["null body", raw("null")],
  ["missing envelope", json({})],
  ["non-array envelope", json({ approvals: { id: "x" }, alerts: "none", requests: 7 })],
  ["malformed date row", json({ approvals: [{ ...approval, punched_at: "not-a-date" }],
    alerts: [{ ...alert, auto_logout_at: "2027-13-45T99:00:00Z" }], requests: [{ ...leave, start_date: "03/10/2027" }] })],
  ["wrong field types", json({ approvals: [{ ...approval, id: 5 }], alerts: [{ ...alert, employee_id: "42" }],
    requests: [{ ...leave, employee_id: 4.5 }] })],
  ["null row", json({ approvals: [null], alerts: [null], requests: [null] })],
];

// spec: F30.ac11 — transient and malformed failures render a retryable error in every queue.
for (const [name, responder] of failures) {
  test(`${name} renders a retryable error instead of an empty queue`, async (t) => {
    network(t, { [APPROVALS]: responder, [ALERTS]: responder, [TIME_OFF]: responder });
    const ui = panels(t);
    await flush();
    const markup = ui.markup();
    assert.match(markup, /role="alert"[^>]*>Unable to load unscheduled clock-in approvals\./);
    assert.match(markup, /role="alert"[^>]*>Unable to load auto-logout alerts\./);
    assert.doesNotMatch(markup, /No pending requests|No auto-logouts recorded|Loading/);
    assert.equal(ui.button(/^Retry unscheduled clock-in approvals$/).type, "button");
    assert.equal(ui.button(/^Retry auto-logout alerts$/).type, "button");
    const queue = mount(ApprovalQueue, {});
    t.after(() => queue.unmount());
    await flush();
    assert.match(queue.markup(), /role="alert"[^>]*>Unable to load time-off requests\./);
    assert.doesNotMatch(queue.markup(), /No pending requests/);
    assert.equal(queue.button(/^Retry time-off requests$/).type, "button");
  });
}

// spec: F30.ac12 — one failed attendance panel preserves its independent sibling.
test("a failed attendance panel leaves the other panel's content in place", async (t) => {
  network(t, { [APPROVALS]: offline, [ALERTS]: json({ alerts: [alert] }) });
  const ui = panels(t);
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Unable to load unscheduled clock-in approvals/);
  assert.match(markup, /Sample Shift Lead/);
  assert.ok(childProps(ui, AutoLogoutAlerts), "alerts panel stays mounted");

  t.mock.restoreAll();
  network(t, { [APPROVALS]: json({ approvals: [approval] }), [ALERTS]: raw("[") });
  const reverse = mount(AttendanceQueuePanels, { timezone: "UTC" });
  t.after(() => reverse.unmount());
  await flush();
  const reverseMarkup = reverse.markup();
  assert.match(reverseMarkup, /Sample Barista/);
  assert.match(reverseMarkup, /Unable to load auto-logout alerts/);
});

// spec: F30.ac13 — retry refetches only its own panel, clears the error and never navigates.
test("retry replaces only the failed panel's error and keeps URL context", async (t) => {
  let refreshes = 0;
  setRouter({ refresh() { refreshes++; } });
  t.after(() => setRouter(undefined));
  const second = deferred<Response>();
  const http = network(t, { [APPROVALS]: [json({ detail: "busy" }, 503), () => second.promise],
    [ALERTS]: json({ alerts: [alert] }) });
  const ui = panels(t);
  await flush();
  assert.match(ui.markup(), /Unable to load unscheduled clock-in approvals/);
  ui.button(/^Retry unscheduled clock-in approvals$/).onClick();
  const retrying = ui.markup();
  assert.match(retrying, /Loading unscheduled clock-in approvals/);
  assert.doesNotMatch(retrying, /Unable to load unscheduled/);
  second.resolve(Response.json({ approvals: [approval] }));
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Sample Barista/);
  assert.doesNotMatch(markup, /role="alert"/);
  assert.equal(http.count(APPROVALS), 2);
  assert.equal(http.count(ALERTS), 1, "sibling is not refetched");
  assert.ok(http.calls.every((call) => !/[?&](store|day)=/.test(call.url)), "queue reads never rewrite filters");
  assert.equal(refreshes, 0, "retry does not refresh or navigate the page");
  assert.equal(typeof (globalThis as { location?: unknown }).location, "undefined");
});

// spec: F30.ac13 — time-off retry clears the error.
test("time-off retry clears its error after success", async (t) => {
  const http = network(t, { [TIME_OFF]: [offline, json({ requests: [leave] })] });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  await flush();
  ui.button(/^Retry time-off requests$/).onClick();
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Employee 43/);
  assert.doesNotMatch(markup, /role="alert"/);
  assert.equal(http.count(TIME_OFF), 2);
});

// spec: F30.ac14 — unmount aborts the in-flight lookup and a late response is ignored.
test("unmount aborts in-flight lookups and late responses do not update state", async (t) => {
  const late = deferred<Response>();
  const http = network(t, { [APPROVALS]: () => late.promise, [ALERTS]: () => late.promise });
  const ui = mount(AttendanceQueuePanels, { timezone: "UTC" });
  assert.equal(http.calls.length, 2);
  ui.unmount();
  assert.ok(http.calls.every((call) => call.init?.signal?.aborted), "every lookup aborted");
  late.resolve(Response.json({ approvals: [approval], alerts: [alert] }));
  await flush();
  assert.match(ui.markup(), /Loading unscheduled clock-in approvals/);
});

// spec: F30.ac14 — out-of-order reloads: only the newest lookup may set state.
test("an obsolete reload cannot overwrite a newer one", async (t) => {
  const first = deferred<Response>();
  const second = deferred<Response>();
  const http = network(t, {
    [APPROVALS]: [json({ approvals: [approval, { ...approval, id: "appr-2", employee_name: "Older Row" }] }),
      () => first.promise, () => second.promise],
    [ALERTS]: json({ alerts: [] }),
  });
  const ui = panels(t);
  await flush();
  const decided = childProps(ui, UnscheduledApprovals)!.onDecided as (id: string) => void;
  decided("appr-2");
  decided("appr-1");
  assert.equal(http.count(APPROVALS), 3);
  const firstReload = http.calls.filter((call) => call.url === APPROVALS)[1];
  assert.equal(firstReload.init?.signal?.aborted, true, "superseded reload is aborted");
  second.resolve(Response.json({ approvals: [{ ...approval, id: "appr-3", employee_name: "Newest Row" }] }));
  await flush();
  first.resolve(Response.json({ approvals: [{ ...approval, id: "appr-9", employee_name: "Stale Row" }] }));
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Newest Row/);
  assert.doesNotMatch(markup, /Stale Row|Older Row/);
});

// spec: F30.ac14 — a stale failure cannot replace a newer success either.
test("an obsolete failed reload does not raise a refresh error", async (t) => {
  const first = deferred<Response>();
  network(t, {
    [APPROVALS]: [json({ approvals: [approval] }), () => first.promise, json({ approvals: [] })],
    [ALERTS]: json({ alerts: [] }),
  });
  const ui = panels(t);
  await flush();
  const decided = childProps(ui, UnscheduledApprovals)!.onDecided as (id: string) => void;
  decided("appr-1");
  decided("appr-1");
  await flush();
  first.resolve(new Response("oops", { status: 500 }));
  await flush();
  const markup = ui.markup();
  assert.match(markup, /No pending requests\./);
  assert.doesNotMatch(markup, /role="alert"/);
});

// Decision flows: the committed write's notice survives a failed refresh (plan §5.7–5.8).
// spec: F30.ac11 — a refresh failure after a successful decision is reported separately and is retryable.
test("a successful decision followed by a failed refresh keeps the row update and reports refresh failure", async (t) => {
  const http = network(t, {
    [APPROVALS]: [json({ approvals: [approval, { ...approval, id: "appr-2", employee_name: "Second Barista" }] }),
      offline, json({ approvals: [] })],
    [ALERTS]: json({ alerts: [] }),
  });
  const ui = panels(t);
  await flush();
  (childProps(ui, UnscheduledApprovals)!.onDecided as (id: string) => void)("appr-1");
  await flush();
  const props = childProps(ui, UnscheduledApprovals);
  assert.ok(props, "the approvals component stays mounted, so its success notice is preserved");
  assert.deepEqual((props.initial as { id: string }[]).map((row) => row.id), ["appr-2"]);
  const markup = ui.markup();
  assert.match(markup, /role="alert"[^>]*>Saved, but unscheduled clock-in approvals could not be refreshed\./);
  assert.match(markup, /Second Barista/);
  assert.doesNotMatch(markup, /Unable to load unscheduled/);
  const posts = http.calls.filter((call) => call.init?.method === "POST");
  assert.equal(posts.length, 0, "refresh never replays the write");
  ui.button(/^Retry unscheduled clock-in approvals$/).onClick();
  await flush();
  assert.doesNotMatch(ui.markup(), /role="alert"/);
  assert.match(ui.markup(), /No pending requests\./);
});

// spec: F30.ac11 — the approvals component reports a committed decision without replay.
test("unscheduled approval decision shows a notice, disables actions while pending and reports to the panel", async (t) => {
  let refreshes = 0;
  setRouter({ refresh() { refreshes++; } });
  t.after(() => setRouter(undefined));
  const post = deferred<Response>();
  const http = network(t, { [`POST ${APPROVALS}/appr-1/decide`]: () => post.promise });
  const decided: string[] = [];
  const ui = mount(UnscheduledApprovals, { initial: [approval], timezone: "UTC", onDecided: (id: string) => decided.push(id) });
  ui.button("Approve").onClick();
  assert.equal(ui.button("Approving…").disabled, true);
  assert.equal(ui.button("Reject").disabled, true);
  post.resolve(Response.json({ ...approval, status: "approved" }));
  await flush();
  assert.deepEqual(decided, ["appr-1"]);
  assert.equal(refreshes, 0, "the panel callback replaces router.refresh");
  assert.equal(http.calls.length, 1);
  assert.match(renderToStaticMarkup(ui.render() as never), /role="status"[^>]*>Clock-in approved\./);
});

// spec: F30.ac11 — a failed decision is an actionable alert and does not report a change.
test("a failed unscheduled decision renders an alert and re-enables actions", async (t) => {
  network(t, { [`POST ${APPROVALS}/appr-1/decide`]: json({ detail: "nope" }, 422) });
  const decided: string[] = [];
  const ui = mount(UnscheduledApprovals, { initial: [approval], timezone: "UTC", onDecided: (id: string) => decided.push(id) });
  ui.button("Reject").onClick();
  await flush();
  assert.deepEqual(decided, []);
  assert.match(text(ui.render() as ReactNode), /Unable to update the approval\. Try again\./);
  assert.equal(ui.button("Reject").disabled, false);
});

// spec: F30.ac13 — without a panel callback the previous refresh behavior remains.
test("unscheduled approvals without a panel callback keep router refresh", async (t) => {
  let refreshes = 0;
  setRouter({ refresh() { refreshes++; } });
  t.after(() => setRouter(undefined));
  network(t, { [`POST ${APPROVALS}/appr-1/decide`]: json({ ...approval, status: "rejected" }) });
  const ui = mount(UnscheduledApprovals, { initial: [approval], timezone: "UTC" });
  ui.button("Reject").onClick();
  await flush();
  assert.equal(refreshes, 1);
});

// spec: F30.ac11 — auto-logout read marks the row locally and reloads; refresh failure is separate.
test("auto-logout read reports to the panel, which marks it read and reports refresh failure", async (t) => {
  const http = network(t, {
    [APPROVALS]: json({ approvals: [] }),
    [ALERTS]: [json({ alerts: [alert] }), json({ detail: "down" }, 503)],
    [`POST ${ALERTS}/alert-1/read`]: json({ ...alert, read_at: "2027-03-01T23:00:00Z" }),
  });
  const ui = panels(t);
  await flush();
  const onChanged = childProps(ui, AutoLogoutAlerts)!.onChanged as (change: object) => void;
  const child = mount(AutoLogoutAlerts, { initial: [alert], timezone: "UTC", onChanged });
  child.button("Mark as read").onClick();
  await flush();
  assert.match(text(child.render() as ReactNode), /Alert marked as read\./);
  await flush();
  const props = childProps(ui, AutoLogoutAlerts)!;
  assert.notEqual((props.initial as { read_at: string | null }[])[0].read_at, null);
  assert.match(ui.markup(), /Saved, but auto-logout alerts could not be refreshed\./);
  assert.equal(http.calls.filter((call) => call.init?.method === "POST").length, 1);
});

// spec: F30.ac11 — time-off decisions disable actions while pending; success notice survives a failed reload.
test("time-off approval keeps its notice when the follow-up reload fails", async (t) => {
  const post = deferred<Response>();
  const http = network(t, {
    [TIME_OFF]: [json({ requests: [leave, { ...leave, id: "leave-2", employee_id: 44 }] }), offline],
    "POST /api/time-off/leave-1/approve": () => post.promise,
  });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  await flush();
  const approve = elements(ui.render()).filter((element) => element.type === "button" && text(element.props.children as ReactNode) === "Approve");
  (approve[0].props.onClick as () => void)();
  for (const button of elements(ui.render()).filter((element) => element.type === "button" && /Approve|Deny|Approving/.test(text(element.props.children as ReactNode)))) {
    assert.equal(button.props.disabled, true);
  }
  assert.equal(http.calls.filter((call) => call.init?.method === "POST").length, 1);
  post.resolve(Response.json({ id: "leave-1", status: "approved", conflicts: [] }));
  await flush();
  const markup = ui.markup();
  assert.match(markup, /role="status"[^>]*>Request approved\./);
  assert.match(markup, /Saved, but time-off requests could not be refreshed\./);
  assert.doesNotMatch(markup, /Employee 43/);
  assert.match(markup, /Employee 44/);
  assert.equal(http.calls.filter((call) => call.init?.method === "POST").length, 1, "no write replay");
});

// spec: F30.ac11 — a failed or session-recovered time-off decision is an actionable alert.
test("time-off decision failures and session recovery are shown, not swallowed", async (t) => {
  network(t, {
    [TIME_OFF]: json({ requests: [leave] }),
    "POST /api/time-off/leave-1/deny": [json({ detail: "Request already decided." }, 409),
      json({ detail: { code: "session_recovered", message: "Session restored. Review your draft and submit again to confirm." } }, 409)],
  });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  await flush();
  ui.button("Deny").onClick();
  await flush();
  assert.match(ui.markup(), /role="alert"[^>]*>Request already decided\./);
  assert.equal(ui.button("Deny").disabled, false);
  ui.button("Deny").onClick();
  await flush();
  assert.match(ui.markup(), /Session restored\. Review your draft and submit again to confirm\./);
  assert.match(ui.markup(), /Employee 43/);
});

// spec: F30.ac14 — an invalid timezone cannot crash rendering of fetched rows.
test("an invalid timezone falls back to UTC instead of throwing", async (t) => {
  network(t, { [APPROVALS]: json({ approvals: [approval] }), [ALERTS]: json({ alerts: [alert] }) });
  const ui = panels(t, "Mars/Olympus");
  await flush();
  const markup = ui.markup();
  assert.match(markup, /Sample Barista/);
  assert.match(markup, /UTC/);
});

// Static composition check for the attendance page contract: one prop, serializable.
// spec: F30.ac12 — the composition renders both panels from a timezone string alone.
test("AttendanceQueuePanels renders both panels from a timezone prop alone", (t) => {
  network(t, { [APPROVALS]: () => new Promise<Response>(() => {}), [ALERTS]: () => new Promise<Response>(() => {}) });
  const markup = renderToStaticMarkup(createElement(AttendanceQueuePanels, { timezone: "UTC" }));
  assert.match(markup, /Unscheduled clock-in approvals/);
  assert.match(markup, /Auto-logout alerts/);
});

// BUG-115: an authorization denial on the post-write reload must not leave stale rows and actions.
// spec: F30.ac10 — a reload denied with 401/403 replaces stale attendance rows with the access message.
for (const status of [401, 403] as const) {
  test(`attendance reload denied with ${status} clears stale rows and actions`, async (t) => {
    network(t, {
      [APPROVALS]: [json({ approvals: [approval, { ...approval, id: "appr-2", employee_name: "Second Barista" }] }),
        json({ detail: "denied" }, status)],
      [ALERTS]: [json({ alerts: [alert] }), json({ detail: "denied" }, status)],
    });
    const ui = panels(t);
    await flush();
    (childProps(ui, UnscheduledApprovals)!.onDecided as (id: string) => void)("appr-1");
    (childProps(ui, AutoLogoutAlerts)!.onChanged as (change: object) => void)({ kind: "read", id: "alert-1" });
    await flush();
    const markup = ui.markup();
    assert.equal(childProps(ui, UnscheduledApprovals), undefined, "no approval actions remain mounted");
    assert.equal(childProps(ui, AutoLogoutAlerts), undefined, "no alert actions remain mounted");
    assert.doesNotMatch(markup, /Second Barista|Sample Shift Lead|Approve|Mark as read|Run auto-logout sweep/);
    assert.doesNotMatch(markup, /could not be refreshed/);
    const access = status === 401 ? /Your session ended\. Sign in again to view unscheduled clock-in approvals\./
      : /You do not have access to unscheduled clock-in approvals\./;
    assert.match(markup, access);
    assert.match(markup, status === 401 ? /Sign in again to view auto-logout alerts\./
      : /You do not have access to auto-logout alerts\./);
  });
}

// spec: F30.ac10 — a time-off reload denied after a decision clears rows but keeps the committed notice.
test("time-off reload denied after a decision clears rows and keeps the decision notice", async (t) => {
  network(t, {
    [TIME_OFF]: [json({ requests: [leave, { ...leave, id: "leave-2", employee_id: 44 }] }), json({ detail: "no" }, 403)],
    "POST /api/time-off/leave-1/approve": json({ id: "leave-1", status: "approved", conflicts: [] }),
  });
  const ui = mount(ApprovalQueue, {});
  t.after(() => ui.unmount());
  await flush();
  elements(ui.render()).filter((element) => element.type === "button" && text(element.props.children as ReactNode) === "Approve")
    .forEach((button, index) => { if (index === 0) (button.props.onClick as () => void)(); });
  await flush();
  const markup = ui.markup();
  assert.match(markup, /role="status"[^>]*>Request approved\./);
  assert.match(markup, /role="alert"[^>]*>You do not have access to time-off requests\./);
  assert.doesNotMatch(markup, /Employee 44|<button/);
  assert.doesNotMatch(markup, /could not be refreshed/);
});

// spec: F30.ac11 — transient reload failures still keep rows (the denial rule does not widen to them).
test("a transient reload failure still keeps rows while a denial does not", async (t) => {
  network(t, {
    [APPROVALS]: [json({ approvals: [approval, { ...approval, id: "appr-2", employee_name: "Second Barista" }] }),
      json({ detail: "busy" }, 503), json({ detail: "gone" }, 403)],
    [ALERTS]: json({ alerts: [] }),
  });
  const ui = panels(t);
  await flush();
  const decided = childProps(ui, UnscheduledApprovals)!.onDecided as (id: string) => void;
  decided("appr-1");
  await flush();
  assert.match(ui.markup(), /Second Barista/);
  assert.match(ui.markup(), /Saved, but unscheduled clock-in approvals could not be refreshed\./);
  ui.button(/^Retry unscheduled clock-in approvals$/).onClick();
  await flush();
  assert.doesNotMatch(ui.markup(), /Second Barista|could not be refreshed/);
  assert.match(ui.markup(), /You do not have access to unscheduled clock-in approvals\./);
});
