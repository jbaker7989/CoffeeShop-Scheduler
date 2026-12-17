import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { setPathname } from "./ui-harness.mts";
import { redirectForArea } from "../app/auth-route.ts";
import { recoveryDestination } from "../app/session-recovery.ts";

const { ManagerNav } = await import("../app/(manager)/manager-nav.tsx");

function nav(path: string, prefix = "", pendingShiftApprovals = 0) {
  setPathname(path);
  try {
    return renderToStaticMarkup(createElement(ManagerNav, { prefix, pendingShiftApprovals }));
  } finally {
    setPathname(undefined);
  }
}

function links(markup: string) {
  return [...markup.matchAll(/<a\b([^>]*)>(.*?)<\/a>/g)].map(([, attributes, body]) => ({
    href: attributes.match(/href="([^"]*)"/)?.[1],
    current: /aria-current="page"/.test(attributes),
    attributes,
    label: body.replace(/<[^>]+>/g, "").trim(),
  }));
}

// spec: F30.ac4 — Manager navigation links to the existing time-off approval queue.
test("manager navigation links to the time-off approval queue", () => {
  const timeOff = links(nav("/dashboard")).find((link) => link.label === "Time-off approvals");
  assert.ok(timeOff, "missing Time-off approvals link");
  assert.equal(timeOff.href, "/time-off");
});

// spec: F30.ac4 — a tenant-routed shell keeps its tenant selector on every destination.
test("tenant-routed navigation keeps the tenant prefix on every link", () => {
  const rendered = links(nav("/t/acme-2/dashboard", "/t/acme-2"));
  assert.equal(rendered.find((link) => link.label === "Time-off approvals")?.href, "/t/acme-2/time-off");
  for (const link of rendered) assert.match(link.href ?? "", /^\/t\/acme-2\//, link.label);
});

// spec: F30.ac5 — the current destination exposes aria-current, with or without a tenant prefix.
test("time-off link is the only current entry on the time-off queue", () => {
  for (const [path, prefix] of [["/time-off", ""], ["/t/acme/time-off", "/t/acme"], ["/time-off", "/t/acme"],
    ["/t/acme/time-off/", "/t/acme"]]) {
    const current = links(nav(path, prefix)).filter((link) => link.current);
    assert.deepEqual(current.map((link) => link.label), ["Time-off approvals"], `${prefix} ${path}`);
  }
});

// spec: F30.ac5 — lookalike and other paths do not mark time-off current.
test("lookalike paths and other sections do not mark time-off current", () => {
  for (const path of ["/time-offer", "/me/time-off", "/t/other/time-off", "/dashboard"]) {
    const current = links(nav(path, "/t/acme")).filter((link) => link.current).map((link) => link.label);
    assert.ok(!current.includes("Time-off approvals"), path);
  }
  assert.deepEqual(links(nav("/t/acme/attendance", "/t/acme")).filter((l) => l.current).map((l) => l.label),
    ["Attendance"]);
  assert.deepEqual(links(nav("/schedule")).filter((l) => l.current).map((l) => l.label), ["Schedule"]);
});

// spec: F30.ac6 — keyboard reachable: real anchors with href in a labelled, wrapping nav.
test("navigation entries are keyboard-reachable links in a wrapping labelled nav", () => {
  const markup = nav("/time-off");
  assert.match(markup, /<nav[^>]*aria-label="Manager navigation"/);
  const navClass = markup.match(/<nav[^>]*class="([^"]*)"/)?.[1] ?? "";
  assert.match(navClass, /\bflex-wrap\b/);
  assert.doesNotMatch(navClass, /\bw-\[\d|\bmin-w-\[|\bwhitespace-nowrap\b|\boverflow-hidden\b/);
  const rendered = links(markup);
  assert.deepEqual(rendered.map((link) => link.label),
    ["Schedule", "Attendance", "Time-off approvals", "Credentials", "Shift approvals"]);
  for (const link of rendered) {
    assert.ok(link.href, link.label);
    assert.doesNotMatch(link.attributes, /tabindex="-1"|aria-disabled/);
    assert.match(link.attributes, /focus-visible:/);
  }
});

// spec: F30.ac6 — the pending shift badge survives and is announced to screen readers.
test("pending shift approvals keep their announced badge", () => {
  assert.match(nav("/dashboard", "", 3), /3<span class="sr-only"> pending<\/span>/);
  assert.match(nav("/dashboard", "", 250), /99\+/);
  assert.doesNotMatch(nav("/dashboard", "", 0), /pending/);
});

// spec: F30.ac7 — role guards remain the authority; manager nav never targets employee self-service.
test("staff remain excluded from the manager queue and nav targets no employee pages", () => {
  assert.equal(redirectForArea({ role: "staff", employee_id: 4 }, "manager"), "/me/schedule");
  assert.equal(redirectForArea({ role: "viewer" }, "manager"), "/login");
  assert.equal(redirectForArea({ role: "manager" }, "manager"), null);
  assert.equal(redirectForArea({ role: "owner" }, "manager"), null);
  const staff = { user_id: "u", tenant_id: "t", role: "staff", employee_id: 4 };
  assert.equal(recoveryDestination("/t/acme/time-off", "/t/acme", staff), "/t/acme/me/schedule");
  assert.equal(recoveryDestination("/t/acme/me/time-off", "/t/acme", staff), "/t/acme/me/time-off");
  for (const link of links(nav("/time-off"))) assert.doesNotMatch(link.href ?? "", /^\/me(\/|$)/);
});
