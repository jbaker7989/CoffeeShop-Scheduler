import assert from "node:assert/strict";
import test from "node:test";
import { formatShiftTime, OpenShiftError, reviewClaimQuote, shiftAction } from "../app/open-shift-actions.ts";

// spec: F75.ac3 — acknowledgement updates the existing claim through the same origin.
test("a pending claim quote is read and acknowledged using the same claim ID", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ quote: "revised-quote" }));
  await reviewClaimQuote("claim-fixture");
  await reviewClaimQuote("claim-fixture", { quote: "revised-quote" });
  const [get, patch] = fetch.mock.calls.map(({ arguments: args }) => args as unknown as [string, RequestInit]);
  assert.equal(get[0], "/api/me/open-shift-claims/claim-fixture/quote");
  assert.equal(get[1].method, "GET");
  assert.equal(patch[0], get[0]);
  assert.equal(patch[1].method, "PATCH");
  assert.equal(patch[1].credentials, "same-origin");
  assert.deepEqual(JSON.parse(String(patch[1].body)), { quote: "revised-quote" });
});

// spec: F75.ac2 — browser retries send the exact same action key through the same-origin gateway.
test("posting a claim preserves the supplied action identity and quote", async (t) => {
  const sent: Array<{ path: string; init?: RequestInit }> = [];
  t.mock.method(globalThis, "fetch", async (path: string, init?: RequestInit) => {
    sent.push({path, init});
    return Response.json({ status: "pending" });
  });
  const payload = { request_id: "synthetic-retry-id", quote: "synthetic-quote" };
  const path = "/me/open-shifts/test/claim";
  await shiftAction(path, payload);
  await shiftAction(path, payload);
  assert.deepEqual(sent[0], sent[1]);
  assert.equal(sent[0].path, "/api" + path);
  assert.equal(sent[0].init?.credentials, "same-origin");
  assert.deepEqual(JSON.parse(String(sent[0].init?.body)), payload);
});

// spec: F75.ac1 — UI can distinguish a stale quote and show stable rule IDs.
test("claim errors expose a typed conflict and deduplicated rule IDs", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({
    detail: {
      message: "Preview again.", code: "new_quote_required",
      issues: [{ rule_id: "TEST-RULE" }, { rule_id: "TEST-RULE" }],
    },
  }, { status: 409 }));
  await assert.rejects(shiftAction("/me/open-shifts/test/preview"), (error: unknown) =>
    error instanceof OpenShiftError && error.code === "new_quote_required" &&
    error.message === "Preview again. TEST-RULE");
});

// spec: F75.ac1 — dates shown for an opening use the declared business timezone.
test("opening time uses the site timezone rather than the browser timezone", () => {
  assert.match(formatShiftTime("2027-01-04T14:00:00Z", "America/New_York"), /9:00\s*AM/);
});
