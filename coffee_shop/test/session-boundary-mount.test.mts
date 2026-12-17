import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { container, setLocation } from "./dom-harness.mts";

const { StrictMode, act, createElement } = await import("react");
const { createRoot } = await import("react-dom/client");
const { SessionRecoveryBoundary } = await import("../app/session-recovery-boundary.tsx");
const { AttendanceQueuePanels } = await import("../app/(manager)/attendance/queue-panels.tsx");
const { ApprovalQueue } = await import("../app/(manager)/time-off/approval-queue.tsx");

const identity = { user_id: "user-1", tenant_id: "tenant-1", role: "manager", employee_id: null };

// The network below the boundary: every request that reaches it is recorded as sent.
function network(t: TestContext) {
  const sent: string[] = [];
  const original = async (input: string | URL | Request) => {
    sent.push(input instanceof Request ? input.url : String(input));
    return new Promise<Response>(() => {});
  };
  const previous = globalThis.fetch;
  globalThis.fetch = original as typeof fetch;
  t.after(() => { globalThis.fetch = previous; });
  return { sent, original };
}

async function render(t: TestContext, child: ReturnType<typeof createElement>, strict = false) {
  const host = container();
  const root = createRoot(host as unknown as Element);
  const tree = createElement(SessionRecoveryBoundary, { identity }, child);
  await act(async () => root.render(strict ? createElement(StrictMode, null, tree) : tree));
  t.after(async () => { await act(async () => root.unmount()); });
  return { host, root };
}

// BUG-116: React runs a child's effects before its parent's, so a queue that loads on
// mount must not reach the network before the boundary installs its tenant/recovery transport.
// spec: F70.ac6 — first-mount client reads keep the browser's tenant prefix.
// spec: F70.ac7 — the boundary transport is installed before child passive reads.
test("first-mount attendance queue reads go through the tenant transport", async (t) => {
  setLocation("http://shop.test/t/acme/attendance?day=2027-03-01&store=4");
  const http = network(t);
  const { host } = await render(t, createElement(AttendanceQueuePanels, { timezone: "UTC" }));
  assert.deepEqual(http.sent.sort(), [
    "http://shop.test/t/acme/api/attendance/auto-logout-alerts",
    "http://shop.test/t/acme/api/attendance/unscheduled-approvals",
  ]);
  assert.match(host.textContent, /Loading unscheduled clock-in approvals/, "children render without waiting");
});

// spec: F70.ac6 — the time-off queue's first read is also tenant-prefixed.
test("first-mount time-off queue read goes through the tenant transport", async (t) => {
  setLocation("http://shop.test/t/acme/time-off");
  const http = network(t);
  await render(t, createElement(ApprovalQueue));
  assert.deepEqual(http.sent, ["http://shop.test/t/acme/api/time-off?status_filter=requested"]);
});

// spec: F61.ac11 — StrictMode remounts keep one installed transport and restore the original on unmount.
test("StrictMode remount keeps first reads prefixed and unmount restores fetch", async (t) => {
  setLocation("http://shop.test/t/acme/attendance");
  const http = network(t);
  const { root } = await render(t, createElement(AttendanceQueuePanels, { timezone: "UTC" }), true);
  assert.ok(http.sent.length >= 2);
  for (const url of http.sent) assert.match(url, /^http:\/\/shop\.test\/t\/acme\/api\/attendance\//);
  assert.notEqual(globalThis.fetch, http.original, "boundary transport is installed while mounted");
  await act(async () => root.unmount());
  assert.equal(globalThis.fetch, http.original, "unmount restores the original fetch");
});

// spec: F70.ac6 — an unprefixed production host leaves same-origin paths unchanged.
test("unprefixed hosts keep relative API paths", async (t) => {
  setLocation("http://acme.shop.test/time-off");
  const http = network(t);
  await render(t, createElement(ApprovalQueue));
  assert.deepEqual(http.sent, ["/api/time-off?status_filter=requested"]);
});

// spec: F61.ac11 — a first-mount read that expires uses the boundary's single renewal and is retried once.
test("first-mount queue read that returns 401 is recovered through the boundary", async (t) => {
  setLocation("http://shop.test/t/acme/time-off");
  const sent: string[] = [];
  const previous = globalThis.fetch;
  let queueReads = 0;
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    sent.push(`${init?.method ?? "GET"} ${url}`);
    if (url.endsWith("/auth/browser/refresh")) return new Response(null, { status: 200 });
    if (url.endsWith("/api/me")) return Response.json(identity);
    queueReads++;
    return queueReads === 1 ? new Response(null, { status: 401 })
      : Response.json({ requests: [{ id: "leave-7", employee_id: 7, start_date: "2027-03-10",
        end_date: "2027-03-11", reason: null, status: "requested" }] });
  }) as typeof fetch;
  t.after(() => { globalThis.fetch = previous; });
  const { host } = await render(t, createElement(ApprovalQueue));
  for (let i = 0; i < 20 && !/Employee 7/.test(host.textContent); i++) {
    await act(async () => { await new Promise((resolve) => setImmediate(resolve)); });
  }
  assert.ok(sent.includes("POST /t/acme/auth/browser/refresh"), sent.join("\n"));
  assert.equal(queueReads, 2, "one original read and one retry");
  assert.match(host.textContent, /Employee 7: 2027-03-10 – 2027-03-11/);
  assert.doesNotMatch(host.textContent, /Your session ended/);
});
