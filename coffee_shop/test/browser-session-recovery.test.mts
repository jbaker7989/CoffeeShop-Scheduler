import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.endsWith("/browser-session-recovery.ts") && specifier === "./session-recovery") {
      return nextResolve("./session-recovery.ts", context);
    }
    return nextResolve(specifier, context);
  },
});
const { renewBrowserSession } = await import("../app/browser-session-recovery.ts");
const identity = { user_id: "u1", tenant_id: "a", role: "manager" };

// spec: F61.ac11 — production browser transport shares rotation between failing requests.
// spec: F61.ac13 — membership is revalidated even while the refresh outcome is shared.
test("browser renewal rotates once but always reads current canonical membership", async () => {
  let rotations = 0;
  let reads = 0;
  let current = identity;
  const transport: typeof fetch = async (url, init) => {
    assert.equal(init?.credentials, "same-origin");
    assert.equal(init?.cache, "no-store");
    if (String(url).endsWith("/auth/browser/refresh")) {
      rotations++;
      assert.equal(init?.method, "POST");
      assert.equal(init?.body, undefined);
      return new Response(null, { status: 200 });
    }
    assert.equal(String(url), "/t/canonical/api/me");
    reads++;
    return Response.json(current);
  };
  assert.deepEqual(await Promise.all([
    renewBrowserSession("/t/canonical", transport), renewBrowserSession("/t/canonical", transport),
  ]), [identity, identity]);
  current = { ...identity, role: "staff" };
  assert.deepEqual(await renewBrowserSession("/t/canonical", transport), current);
  assert.equal(rotations, 1);
  assert.equal(reads, 3);
});

// spec: F61.ac12 — rejected rotations never call /me or retry the refresh endpoint.
test("browser revocation and network errors terminate without looping", async () => {
  for (const kind of ["revoked", "offline"]) {
    let attempts = 0;
    const transport: typeof fetch = async (url) => {
      assert.ok(String(url).endsWith("/auth/browser/refresh"));
      attempts++;
      if (kind === "offline") throw new Error("offline");
      return new Response(null, { status: 401 });
    };
    assert.equal(await renewBrowserSession(`/t/${kind}`, transport), null);
    assert.equal(await renewBrowserSession(`/t/${kind}`, transport), null);
    assert.equal(attempts, 1);
  }
});
