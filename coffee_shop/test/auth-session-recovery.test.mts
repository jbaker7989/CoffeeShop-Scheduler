import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const app = new URL("../app/", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier === "next/headers") return {
        url: `data:text/javascript,export async function headers() { return new Headers(globalThis.__cs113Headers ?? { "x-session-return": "/schedule?location_id=4%26week=2026-12-07", host: "acme.example.test" }); }`,
        shortCircuit: true,
      };
      if (specifier === "next/navigation") return {
        url: `data:text/javascript,export function redirect(path) { throw new Error(path); }`, shortCircuit: true,
      };
      if (specifier === "./auth-route" || specifier === "./session-recovery") return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});
const { fetchGateway } = await import("../app/auth-session.ts");

// spec: F70.ac4 — any protected server read preserves context on expiry, including after /me succeeded.
test("server-side expiry preserves original page context for renewal", async (context) => {
  context.mock.method(globalThis, "fetch", async () => new Response(null, { status: 401 }));
  await assert.rejects(fetchGateway("/stores"), (error: Error) => {
    const returned = new URLSearchParams(error.message.split("?")[1]).get("returnTo");
    assert.equal(returned, "/schedule?location_id=4&week=2026-12-07");
    return true;
  });
});

// spec: F70.ac6 — server component reads carry the browser's canonical tenant selector upstream.
test("server reads retain the development tenant prefix", async (context) => {
  globalThis.__cs113Headers = { "x-session-return": "/t/acme/schedule?week=2026-12-07", host: "localhost:3000" };
  context.after(() => { delete globalThis.__cs113Headers; });
  context.mock.method(globalThis, "fetch", async (url) => {
    assert.ok(String(url).endsWith("/t/acme/me"));
    return Response.json({ role: "manager" });
  });
  assert.equal((await fetchGateway("/me")).status, 200);
});
