import assert from "node:assert/strict";
import { test } from "node:test";
import { loginRedirectForPath } from "../app/auth-route.ts";
import {
  recoveryDestination, createSessionRenewal, createRecoveryFetch,
} from "../app/session-recovery.ts";

const identity = { user_id: "u1", tenant_id: "a", role: "manager", employee_id: null };
const context = "/t/acme/schedule?location_id=4&date=2026-12-13&week=2026-12-07&role=Barista&status=draft";

// spec: F70.ac4 — the original bookmark and all context survive the guard and renewal.
test("missing access cookie navigates through renewal to the original bookmark", () => {
  const redirect = loginRedirectForPath(context, false)!;
  assert.ok(redirect.startsWith("/t/acme/session-refresh?"));
  const destination = new URLSearchParams(redirect.split("?")[1]).get("returnTo");
  assert.equal(recoveryDestination(destination, "/t/acme", identity), context);
  assert.equal(loginRedirectForPath(context, true), null);
});

// spec: F70.ac5 — reject foreign routes, including encoded separators and role mismatch.
test("return destination is restricted to known same-tenant pages", () => {
  for (const path of ["https://evil.test/schedule", "//evil.test", "/t/other/schedule", "/t/acme/%2fschedule",
    "/t/acme/schedule/../login", "/t/acme/unknown", "/schedule", "/t/acme/me/schedule"]) {
    assert.equal(recoveryDestination(path, "/t/acme", identity), "/t/acme/dashboard", path);
  }
  assert.equal(recoveryDestination("/me/schedule?week=2026-12-07", "", {
    ...identity, role: "staff", employee_id: 2,
  }), "/me/schedule?week=2026-12-07");
});

// spec: F61.ac11 — callers awaiting the same attempt share its result.
test("two simultaneous failures produce one refresh", async () => {
  let calls = 0;
  const renew = createSessionRenewal(async () => { calls++; await Promise.resolve(); return identity; });
  const results = await Promise.all([renew(), renew()]);
  assert.deepEqual(results, [identity, identity]);
  assert.equal(calls, 1);
});

// spec: F61.ac12 — failure is cached during the recovery window, with no retry loop.
test("revoked or unavailable renewal stays failed for this cycle", async () => {
  for (const failure of [null, new Error("offline")]) {
    let calls = 0;
    const renew = createSessionRenewal(async () => { calls++; if (failure) throw failure; return null; });
    assert.equal(await renew(), null);
    assert.equal(await renew(), null);
    assert.equal(calls, 1);
  }
});

// spec: F61.ac9 — recovery leaves the caller's mounted draft intact with reconfirmation status.
// spec: F61.ac10 — a failed mutation is never replayed.
test("write expiry retains draft and asks for a fresh submission", async () => {
  const draft = { start_at: "2026-12-14T09:00Z" };
  let calls = 0;
  const statuses: string[] = [];
  const fetcher = createRecoveryFetch(async () => { calls++; return new Response(null, { status: 401 }); },
    async () => identity, identity, (status) => statuses.push(status));
  const response = await fetcher("/api/schedule/1/assignments", { method: "POST", body: JSON.stringify(draft) });
  assert.equal(response.status, 409);
  assert.equal((await response.json()).detail.code, "session_recovered");
  assert.equal(draft.start_at, "2026-12-14T09:00Z");
  assert.deepEqual(statuses, ["restoring", "reconfirm"]);
  assert.equal(calls, 1);
});

// spec: F61.ac13 — no draft may remain available after an authority change.
test("identity changes and revocation invalidate the draft", async () => {
  for (const next of [null, { ...identity, user_id: "u2" }, { ...identity, tenant_id: "b" },
    { ...identity, role: "staff" }, { ...identity, employee_id: 3 }]) {
    const statuses: string[] = [];
    const fetcher = createRecoveryFetch(async () => new Response(null, { status: 401 }),
      async () => next, identity, (status) => statuses.push(status));
    await fetcher("/api/example", { method: "PATCH" });
    assert.equal(statuses.at(-1), "discard");
  }
});

// spec: F61.ac11 — simultaneous failed writes use one renewal and each return for reconfirmation.
// spec: F61.ac10 — concurrency does not duplicate either mutation.
test("concurrent writes share renewal without replaying either request", async () => {
  let refreshes = 0;
  let mutations = 0;
  const renew = createSessionRenewal(async () => { refreshes++; return identity; });
  const fetcher = createRecoveryFetch(async () => { mutations++; return new Response(null, { status: 401 }); },
    renew, identity, () => {});
  const responses = await Promise.all([
    fetcher("/api/example", { method: "POST" }), fetcher("/api/example", { method: "DELETE" }),
  ]);
  assert.deepEqual(responses.map((response) => response.status), [409, 409]);
  assert.equal(refreshes, 1);
  assert.equal(mutations, 2);
});

// spec: F61.ac12 — a failed retry within the cycle cannot trigger another rotation.
test("a repeated failure reuses the bounded outcome and permits later independent renewal", async () => {
  let now = 0;
  let calls = 0;
  const renew = createSessionRenewal(async () => { calls++; return identity; }, () => now);
  await renew();
  await renew();
  assert.equal(calls, 1);
  now = 16_000;
  await renew();
  assert.equal(calls, 2);
});

// spec: F61.ac12 — sign-out cannot accidentally renew an expired session.
test("logout is never intercepted as a recoverable write", async () => {
  let attempts = 0;
  const fetcher = createRecoveryFetch(async () => new Response(null, { status: 401 }),
    async () => { attempts++; return identity; }, identity, () => assert.fail("unexpected recovery"));
  const response = await fetcher("/api/auth/logout", { method: "POST" });
  assert.equal(response.status, 401);
  assert.equal(attempts, 0);
});

// spec: F70.ac6 — mounted workflows keep API requests within the selected tenant.
test("tenant API transport scopes local requests and preserves foreign requests", async () => {
  const { createTenantFetch } = await import("../app/session-recovery.ts");
  const calls: string[] = [];
  const scoped = createTenantFetch("/t/acme", "https://localhost", async (input, init) => {
    calls.push(input instanceof Request ? input.url : String(input));
    if (input instanceof Request) assert.equal(await input.text(), "draft");
    else assert.equal(init?.method, "POST");
    return new Response(null, { status: 200 });
  });
  await scoped("/api/example?week=2026-12-07", { method: "POST" });
  await scoped(new Request("https://localhost/api/example", { method: "PATCH", body: "draft" }));
  await scoped("https://foreign.test/api/example", { method: "POST" });
  assert.deepEqual(calls, ["https://localhost/t/acme/api/example?week=2026-12-07",
    "https://localhost/t/acme/api/example", "https://foreign.test/api/example"]);
});

// spec: F61.ac15 — reads retain query context and get exactly one safe retry.
test("an expired API read renews and retries its original context once", async () => {
  const path = "/api/schedule?location_id=4&week=2026-12-07";
  let reads = 0;
  const statuses: string[] = [];
  const fetcher = createRecoveryFetch(async (url) => {
    assert.equal(url, path);
    reads++;
    return new Response(null, { status: reads === 1 ? 401 : 200 });
  }, async () => identity, identity, (status) => statuses.push(status));
  assert.equal((await fetcher(path)).status, 200);
  assert.equal(reads, 2);
  assert.deepEqual(statuses, ["restoring", "restored"]);
});

// spec: F61.ac12 — a refused read retry fails closed without another rotation.
// spec: F61.ac15 — an idempotent read is never retried more than once.
test("a second read denial terminates instead of recursing into renewal", async () => {
  let reads = 0;
  let renewals = 0;
  const statuses: string[] = [];
  const fetcher = createRecoveryFetch(async () => { reads++; return new Response(null, { status: 401 }); },
    async () => { renewals++; return identity; }, identity, (status) => statuses.push(status));
  assert.equal((await fetcher("/api/example")).status, 401);
  assert.equal(reads, 2);
  assert.equal(renewals, 1);
  assert.deepEqual(statuses, ["restoring", "discard"]);
});

// spec: F61.ac9 — explicit resubmission clears the reconfirmation prompt after a successful save.
// spec: F61.ac10 — the second write occurs only when the caller submits again.
test("a later explicit successful write clears the reconfirmation status", async () => {
  let calls = 0;
  const statuses: string[] = [];
  const fetcher = createRecoveryFetch(async () => {
    calls++;
    return new Response(null, { status: calls === 1 ? 401 : 200 });
  }, async () => identity, identity, (status) => statuses.push(status));
  assert.equal((await fetcher("/api/example", { method: "POST" })).status, 409);
  assert.equal(calls, 1);
  assert.equal((await fetcher("/api/example", { method: "POST" })).status, 200);
  assert.equal(calls, 2);
  assert.deepEqual(statuses, ["restoring", "reconfirm", "restored"]);
});
