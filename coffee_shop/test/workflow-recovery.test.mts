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
