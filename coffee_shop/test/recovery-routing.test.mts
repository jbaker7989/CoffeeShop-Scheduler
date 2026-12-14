import assert from "node:assert/strict";
import { test } from "node:test";
import config from "../next.config.ts";

// spec: F70.ac6 — all existing protected pages can be reached through their tenant-prefixed URL.
test("tenant page rewrites follow the gateway exceptions", async () => {
  const routes = await config.rewrites!() as Array<{ source: string; destination: string }>;
  const page = routes.findIndex((route) => route.source === "/t/:tenant/:path*");
  assert.ok(page >= 0);
  assert.equal(routes[page].destination, "/:path*");
  for (const source of ["/t/:tenant/api/:path*", "/t/:tenant/auth/browser/:path*"]) {
    const gateway = routes.findIndex((route) => route.source === source);
    assert.ok(gateway >= 0 && gateway < page);
  }
});
