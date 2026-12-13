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

const { PublishControls, VersionHistory, publishReviewedDraft, reviewedRoster } = await import("../app/(manager)/schedule/publication.tsx");
const { NotificationList } = await import("../app/(employee)/me/notifications/notice.tsx");

const review = { revision: 7, location_id: 17, week_start: "2027-01-04", baseline_schedule_id: null, baseline_version: null };

// spec: F74.ac12
test("publication review names store, week and draft revision", () => {
  const markup = renderToStaticMarkup(createElement(PublishControls, { check: { can_publish: true, issues: [], review } }));
  assert.match(markup, /Store #17.*2027-01-04.*revision 7/);
});

// spec: F74.ac16
test("conflicts disable Publish until a refreshed draft is reviewed", () => {
  const markup = renderToStaticMarkup(createElement(PublishControls, {
    check: { can_publish: true, issues: [], review },
    feedback: { message: "The draft changed. Review again.", error: true, requiresReview: true },
  }));
  assert.match(markup, /<button[^>]* disabled=""/);
  assert.match(markup, /Review refreshed draft/);
});

// spec: F74.ac19
test("a preflight newer than the displayed roster cannot authorize publication", () => {
  assert.equal(reviewedRoster({ row_version: 6, location_id: 17, week_start: review.week_start },
    { can_publish: true, issues: [], review }), null);
  assert.deepEqual(reviewedRoster({ row_version: 7, location_id: 17, week_start: review.week_start },
    { can_publish: true, issues: [], review })?.review, review);
});

// spec: F74.ac19
test("checks without a reviewed identity cannot enable Publish", () => {
  const markup = renderToStaticMarkup(createElement(PublishControls, { check: { can_publish: true, issues: [] } }));
  assert.match(markup, /<button[^>]* disabled=""/);
});

// spec: F74.ac16
// spec: F74.ac19
test("publish submits reviewed identity and refreshes on a conflict", async (context) => {
  const events: string[] = [];
  context.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/schedule/draft/publish");
    assert.deepEqual(JSON.parse(options.body), review);
    assert.equal(options.credentials, "same-origin");
    return Response.json({ detail: { code: "stale_review", message: "Review the latest draft." } }, { status: 409 });
  });
  await publishReviewedDraft("draft", review, {
    feedback: (value) => events.push(`${value.requiresReview}:${value.message}`),
    refresh: () => events.push("refresh"), refreshSession: () => assert.fail("unexpected refresh session"),
  });
  assert.deepEqual(events, ["true:Review the latest draft.", "refresh"]);
});

// spec: F74.ac3
test("a binding rule disables Publish and explains the refusal", () => {
  const markup = renderToStaticMarkup(createElement(PublishControls, { check: {
    can_publish: false, issues: [{
      group: "legality", rule_id: "minor-cap", reason: "Four hours maximum", employee_id: 11, shift_id: "shift-a",
    }],
  }}));
  assert.match(markup, /Publication blocked/);
  assert.match(markup, /minor-cap.*Four hours maximum/);
  assert.match(markup, /<button[^>]* disabled=""/);
});

// spec: F74.ac1
test("a passing check enables Publish and success shows the new version", () => {
  const check = { can_publish: true, issues: [], review };
  const ready = renderToStaticMarkup(createElement(PublishControls, { check }));
  assert.match(ready, /Pre-publish checks passed/);
  assert.doesNotMatch(ready, / disabled=""/);
  const published = renderToStaticMarkup(createElement(PublishControls, {
    check, feedback: { message: "Published version 2." },
  }));
  assert.match(published, /Published version 2\./);
});

// spec: F74.ac5
test("version history identifies the assignment removed from a week", () => {
  const removed = {
    shift_id: "shift-a", employee_id: 11, role: "Barista", station_id: "bar", is_meal_break_covered: true,
    start_at: "2027-01-04T14:00:00Z", end_at: "2027-01-04T18:00:00Z",
  };
  const markup = renderToStaticMarkup(createElement(VersionHistory, {
    timezone: "America/New_York", versions: [{
      schedule_id: "schedule-a", version: 2, published_at: "2027-01-01T12:00:00Z",
      diff: { removed: [removed], added: [], changed: [] },
    }],
  }));
  assert.match(markup, /Version 2/);
  assert.match(markup, /Removed.*Employee 11.*Meal break covered/);
});

// spec: F74.ac4
test("notifications render the published week and allow only unread entries to be dismissed", () => {
  const notice = {
    id: "notice-a", schedule_id: "schedule-a", location_id: 17, week_start: "2027-01-04",
    created_at: "2027-01-01T12:00:00Z", version: 2, read_at: null,
  };
  const markup = renderToStaticMarkup(createElement(NotificationList, {
    notices: [notice, { ...notice, id: "notice-b", version: 1, read_at: notice.created_at }], dismiss() {},
  }));
  assert.match(markup, /Schedule version 2 published/);
  assert.match(markup, /Store #17.*2027-01-04/);
  assert.match(markup, /Schedule version 1 published/);
  assert.equal(markup.match(/Mark as read/g)?.length, 1);
});

// spec: F75.ac3 — a private claim outcome appears chronologically alongside schedule notices.
test("rejected claims appear in the inbox with a link to the claim history", () => {
  const markup = renderToStaticMarkup(createElement(NotificationList, {
    notices: [{
      id: "schedule-notice", schedule_id: "schedule-a", location_id: 17, week_start: "2027-01-04",
      created_at: "2027-01-01T12:00:00Z", version: 2, read_at: "2027-01-01T12:30:00Z",
    }],
    outcomes: [{ id: "claim-notice", outcome: "rejected", created_at: "2027-01-01T14:00:00Z", read_at: null }],
    dismiss() {},
  }));
  assert.match(markup, /Open-shift claim rejected.*href="\/me\/open-shifts".*Schedule version 2 published/);
  assert.equal(markup.match(/Mark as read/g)?.length, 1);
});
