import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const app = new URL("../app/", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app) && specifier === "next/navigation") {
      return nextResolve("next/navigation.js", context);
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.startsWith(app) && url.endsWith(".tsx")) {
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
      });
      return { format: "module", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});

const { DraftEditFeedback, saveDraftEdit } = await import("../app/(manager)/schedule/draft-edit.tsx");
const { reviewedRoster } = await import("../app/(manager)/schedule/publication.tsx");

// spec: F74.ac19
test("saving a draft invalidates its earlier publication review", async (context) => {
  const check = { can_publish: true, issues: [], review: {
    revision: 7, location_id: 17, week_start: "2027-01-04", baseline_schedule_id: null, baseline_version: null,
  } };
  let revision = 7;
  context.mock.method(globalThis, "fetch", async () => Response.json({ row_version: 8, warnings: [] }));
  await saveDraftEdit("/api/schedule/draft/assignments/assignment", revision, "DELETE", undefined, {
    feedback: (value) => assert.equal(value.message, "Draft saved."),
    refresh: () => { revision = 8; }, refreshSession: () => assert.fail("unexpected session refresh"),
  });
  assert.equal(reviewedRoster({ row_version: revision, location_id: 17, week_start: "2027-01-04" }, check), null);
});

// spec: F74.ac7
test("a refused edit exposes the binding rule and reason inline", () => {
  const markup = renderToStaticMarkup(createElement(DraftEditFeedback, { feedback: {
    error: true, message: "Draft edit refused by schedule rules.",
    issues: [{ group: "legality", rule_id: "minor-cap", reason: "Four hours maximum" }],
  }}));
  assert.match(markup, /role="alert"/);
  assert.match(markup, /minor-cap.*Four hours maximum/);
});

// spec: F74.ac9
test("a saved edit renders a soft utilisation warning", () => {
  const markup = renderToStaticMarkup(createElement(DraftEditFeedback, { feedback: {
    message: "Draft saved.",
    issues: [{ group: "utilisation", rule_id: "COV-UTIL-TARGET", reason: "Two staff-hours needed." }],
  }}));
  assert.match(markup, /role="status"/);
  assert.match(markup, /COV-UTIL-TARGET.*Two staff-hours needed/);
});

// spec: F74.ac10
test("a stale edit sends If-Match, displays the conflict, and reloads the draft", async (context) => {
  const events: string[] = [];
  const path = "/api/schedule/draft/assignments/assignment";
  const body = { start_at: "2027-01-04T14:00Z", end_at: "2027-01-04T18:00Z" };
  context.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, path);
    assert.equal(options.method, "PATCH");
    assert.equal(options.headers["If-Match"], '"7"');
    assert.equal(options.credentials, "same-origin");
    assert.deepEqual(JSON.parse(options.body), body);
    return Response.json({ detail: { code: "stale_version", message: "The draft changed." } }, { status: 409 });
  });
  await saveDraftEdit(path, 7, "PATCH", body, {
    feedback: (value) => events.push(`${value.error}:${value.message}`),
    refresh: () => events.push("reload"),
    refreshSession: () => assert.fail("unexpected session refresh"),
  });
  assert.deepEqual(events, ["true:The draft changed.", "reload"]);
});

// spec: F61.ac9 — the real editor receives reconfirmation without reload or navigation.
// spec: F61.ac10 — the editor transport sends exactly one mutation on expiry.
test("session recovery leaves the draft editor ready for explicit resubmission", async (context) => {
  const { createRecoveryFetch } = await import("../app/session-recovery.ts");
  const me = { user_id: "u1", tenant_id: "a", role: "manager" };
  let mutations = 0;
  const recovered = createRecoveryFetch(async () => {
    mutations++;
    return new Response(null, { status: 401 });
  }, async () => me, me, () => {});
  context.mock.method(globalThis, "fetch", recovered);
  const events: string[] = [];
  await saveDraftEdit("/api/schedule/1/assignments", 7, "POST", { employee_id: 1 }, {
    feedback: (value) => events.push(value.message),
    refresh: () => assert.fail("draft must stay mounted"),
    refreshSession: () => assert.fail("draft must stay mounted"),
  });
  assert.equal(mutations, 1);
  assert.deepEqual(events, ["Session restored. Review your draft and submit again to confirm."]);
});
