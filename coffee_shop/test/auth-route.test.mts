import assert from "node:assert/strict";
import { test } from "node:test";
import { loginRedirectForPath } from "../app/auth-route.ts";

// spec: F70.ac4 — CS-113 protects pages while preserving the recovery destination.
test("protected routes send requests without an access cookie to renewal", () => {
  for (const path of ["/dashboard", "/schedule", "/schedule/week", "/rules", "/apiary"]) {
    assert.equal(loginRedirectForPath(path, false), `/session-refresh?returnTo=${encodeURIComponent(path)}`, path);
    assert.equal(loginRedirectForPath(path, true), null, path);
  }
  assert.equal(loginRedirectForPath("/t/acme/dashboard", false), "/t/acme/session-refresh?returnTo=%2Ft%2Facme%2Fdashboard");
  assert.equal(loginRedirectForPath("/t/acme/schedule", false), "/t/acme/session-refresh?returnTo=%2Ft%2Facme%2Fschedule");
});

// spec: F70.ac4 — refresh itself stays public to avoid navigation loops.
test("public pages, gateway routes, and assets pass without an access cookie", () => {
  for (const path of [
    "/", "/login", "/session-refresh", "/api", "/api/stores", "/auth/browser/login",
    "/_next/static/chunks/app.js", "/_next/image", "/favicon.ico", "/window.svg",
    "/t/acme/login", "/t/acme/session-refresh", "/t/acme/api/stores", "/t/acme/auth/browser/login",
  ]) {
    assert.equal(loginRedirectForPath(path, false), null, path);
  }
});
