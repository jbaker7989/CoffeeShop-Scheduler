# Coffee Shop Scheduler — Backlog

Stories derived from [`FEATURES.md`](./FEATURES.md). Each story links back to its feature (F#) and carries: **Priority**, **Size**, **Status**, **Description**, **Detailed specifications** (the story's acceptance criteria), **Developer**, **Started** (datetime work began), and **Duration** (development time — estimate until work starts, actual once done). The feature catalogue owns the product-level expected outcome; this backlog owns the implementable, verifiable work. Every feature must have at least one linked story.

Backlog created: 2026-11-10.

**Conventions**
- **Priority:** `P0` (blocks everything) · `P1` (core Phase 1) · `P2` (credible demo) · `P3` (hardening / later phase) — inherited from the linked feature.
- **Size:** `XS` (<0.5d) · `S` (~1d) · `M` (2–4d) · `L` (1–2wk) · `XL` (multi-week).
- **Duration:** when a story is not started, this is the planned estimate from Size (XS≈0.5d, S≈1d, M≈3d, L≈8d, XL≈15d). Replace with actuals as work completes.
- **Developer / Started:** `Unassigned` / `—` until a person picks up the story. Fill these in on assignment.

Stories are grouped by priority tier and ordered by dependency within each tier.

---

## UI/UX audit follow-up

These 25 stories capture the manager and employee usability review. The audit used authenticated demo checks, source review, and rollback-only PostgreSQL reproductions. The mobile and assistive-technology items still require interactive verification.

Within each priority, stories are ordered by estimated size and then by audit rank. The priorities reflect the impact of the finding on this workflow. Use the dependencies to sequence implementation.

### P0 — Protect attendance, sessions, and publication

#### CS-111 — Preview the attendance impact of a punch correction

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-12-12) — PR #78; preview route + server-side approval guard with shared stream lock, migration 0063 (active-manager check), F73.ac17–ac22; includes the authorized minimal BUG-102 auto-logout overlap. Verified green (offline gates, seeded attendance suites, 0063 round-trip, frontend 47/0). Merged to main (reconciled with CS-112: 0063 re-pointed onto 0062).
- **Developer:** Codex (dev) + Claude (verify) · **Started:** 2026-12-12 · **Duration:** ~1d
- **Description:** As a manager, I want to see how a proposed correction affects the work session before I approve it so I can fix a punch without losing valid hours.
- **Audit evidence:** A rollback-only test changed a 10:00 PM clock-in to 6:15 AM after the 6:00 AM clock-out. The write succeeded and the original day changed from 480 actual minutes to no actual total. [Attendance calculation](./api/attendance.py#L121) · [Correction review](<../coffee_shop/app/(manager)/attendance/correction-form.tsx>)
- **Dependencies:** CS-075. Coordinate validation and preview support with CS-122.
- **Detailed specifications:**
  1. Preview uses the same calculation as the saved attendance board and shows before-and-after punch time, actual minutes, variance, and affected business dates. Reviewing creates no correction or audit row.
  2. Approval revalidates the currently effective punch and the proposed session ordering. Clock-out before clock-in, reversed breaks, and a stale target receive specific errors and leave recorded totals unchanged.
  3. A valid overnight correction preserves the tenant-local business-day rules. If a valid edit moves the session to another day, both affected dates are shown before approval.
  4. An approved correction appends the replacement and audit entry atomically. The refreshed board shows the effective totals and prior punch time.
- **Verification and edge cases:** Test the 480-minute reproduction, a valid overnight adjustment, equal timestamps, a repeated DST hour, and a competing manager correction.

#### CS-112 — Show approval status alongside recorded unscheduled hours

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-12-12) — PR #77; per-session review-state visibility + `decided_by` actor/time migration 0062, F73.ac30–ac35. Verified green (offline gates, seeded attendance suites incl. isolation gate, 0062 round-trip, frontend 44/0). Merged to main (ahead of CS-111; migration 0062).
- **Developer:** Codex (dev) + Claude (verify) · **Started:** 2026-12-12 · **Duration:** ~1d
- **Description:** As a manager reviewing attendance, I want to distinguish time worked from authorization status so I can resolve disputed unscheduled work and reconcile totals.
- **Audit evidence:** A rollback-only test showed 480 actual minutes while an unscheduled clock-in was pending and again after rejection. The attendance calculation has no approval context. [Attendance calculation](./api/attendance.py#L142) · [Approval decision](./api/db.py#L482)
- **Dependencies:** CS-075. The attendance and payroll owners must define how each review state is consumed before connecting reviewed totals to exports.
- **Detailed specifications:**
  1. The board associates an unscheduled session with its approval and shows Pending, Approved, Disputed, or No approval record beside the recorded minutes. Employee timesheets show the corresponding status for the employee's own entries.
  2. Approval or rejection changes the review state while preserving the raw punches and recorded minutes. Older punches without approval data display an explicit status.
  3. Any reviewed total is explicitly labeled and follows the agreed rules for unresolved entries. Existing downstream consumers receive a documented contract for recorded and reviewed values.
  4. Review updates retain the decision actor and time, and a second conflicting decision is rejected or returns the recorded outcome.
- **Verification and edge cases:** Test pending and rejected eight-hour sessions, an approved session spanning midnight, a legacy row, and two concurrent decisions.

#### CS-113 — Restore the active workflow after session expiry

- **Feature:** [F61](./FEATURES.md#f61-auth--per-tenant-rbac) / [F70](./FEATURES.md#f70-tenant-routing) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-12-14) — PR #81 (merged to main); validated same-tenant return-context restore via allowlisted route id, mid-edit draft preservation without mutation replay, bounded single-refresh, revocation/role-change clearing, and foreign-destination rejection; F61/F70 acceptance ids added. Verified green (offline gates, seeded suite 1638/0, frontend npm test/lint/tsc). Reconciled against main (up-to-date) before merge.
- **Developer:** Codex (dev) + Claude (verify) · **Started:** 2026-12-14 · **Duration:** ~1d
- **Description:** As an employee or manager, I want session renewal to return me to the task I was doing so I can continue without re-entering work.
- **Audit evidence:** A protected schedule link sent an employee to `/login` when the access cookie was missing even though the refresh cookie was present. The standalone refresh flow uses `/dashboard` as its success destination. [Route guard](../coffee_shop/app/auth-route.ts#L5) · [Refresh flow](../coffee_shop/app/session-recovery.ts#L9)
- **Dependencies:** CS-061 and CS-070. Shared recovery supplies the session behavior for CS-116, CS-119, and CS-126.
- **Detailed specifications:**
  1. A valid refresh restores the permitted same-tenant route and its store, date, week, and filter context. Destinations come from a validated internal route identifier or equivalent allowlist.
  2. An expired session during a write keeps the draft available to the same user and clearly asks for reconfirmation. Automatic recovery does not replay a mutation.
  3. An expired, revoked, or unavailable refresh ends at sign-in without looping. A role or tenant change clears incompatible return state and drafts.
  4. Concurrent failures in one browser produce a bounded refresh attempt, with clear status on success or failure.
- **Verification and edge cases:** Test opening an existing bookmark after the access cookie expires, mid-edit expiry, two simultaneous requests, session revocation, role changes, and invalid return destinations.

#### CS-114 — Publish the draft revision the manager reviewed

- **Feature:** [F74](./FEATURES.md#f74-schedule-review-edit--publish-workflow) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-12-14) — PR #80 (merged to main); publish now submits the reviewed draft revision and the server re-verifies that revision plus the live-schedule baseline inside the existing publication lock, returns an actionable conflict (requiring re-review) on a changed revision, and is idempotent on retry (no duplicate notices/snapshots); F74 acceptance ids added. Verified green (offline gates, seeded suite 1630/0, frontend npm test/lint/tsc).
- **Developer:** Codex (dev) + Claude (verify) · **Started:** 2026-12-14 · **Duration:** ~1d
- **Description:** As a publishing manager, I want approval tied to the version I reviewed so employees receive the assignments I approved.
- **Audit evidence:** The Publish action sends a schedule ID. Draft edits use revision checks, but publication can validate and publish a newer draft than the one presented to the manager. [Publish UI](<../coffee_shop/app/(manager)/schedule/publication.tsx>) · [Publish transaction](./api/schedule_publish.py#L398)
- **Dependencies:** CS-077 and CS-078. Add concurrent publication coverage in CS-126.
- **Detailed specifications:**
  1. The review includes the store, week, and draft revision. Publish submits the reviewed revision with the request.
  2. Inside the existing publication lock, the server verifies the reviewed revision and the applicable live-schedule baseline before writing publication state or notices.
  3. When the revision changed, show an actionable conflict and the new draft or a diff. Publication requires review again.
  4. Retrying publication of the same already-published revision returns its existing result without duplicate notices or snapshots.
- **Verification and edge cases:** Test two managers editing and publishing the same draft, concurrent publishing across stores, stale preflight, and a lost response after a successful publish.

### P1 — Unblock daily employee and manager work

#### CS-115 — Link the time-off queue from manager navigation

- **Feature:** [F72](./FEATURES.md#f72-availability--time-off--pto-intake) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Done (2026-12-17) — PR #82 (merged to main); manager navigation links the Time-off approvals queue with role-guarded access. Delivered in the CS-115/116/117/BUG-111 parallel batch, independently validated.
- **Developer:** Claude (implementation/tests), Codex (orchestration/validation/review) · **Started:** 2026-12-17 · **Duration:** Same-day parallel batch; individual time not measured
- **Description:** As a manager, I want to reach Time-off approvals from the regular menu so I can act on pending requests.
- **Audit evidence:** The live manager menu omitted Time off while the manager API returned one pending request. [Manager navigation](<../coffee_shop/app/(manager)/layout.tsx>)
- **Dependencies:** CS-030 and CS-074. CS-134 adds cross-queue counts and prioritization.
- **Detailed specifications:**
  1. The manager menu includes a working **Time-off approvals** entry to the existing queue.
  2. The entry is reachable through keyboard navigation and visible at desktop and phone widths, or through the standard overflow menu.
  3. The employee workspace keeps its self-service time-off destination and role authorization still guards the manager queue.
  4. The current destination is identified in the navigation.
- **Verification and edge cases:** Test direct and menu navigation for manager, owner, and employee roles, including a queue with pending work.

#### CS-116 — Distinguish loading, empty, and failed queues

- **Feature:** [F30](./FEATURES.md#f30-manager-facing-web-ui-umbrella) / [F72](./FEATURES.md#f72-availability--time-off--pto-intake) / [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-12-17) — PR #82 (merged to main); queues distinguish loading, empty-after-success, and failed states with distinct auth/transient messaging and safe retry; related defects BUG-115/BUG-116 fixed. Delivered in the CS-115/116/117/BUG-111 parallel batch, independently validated.
- **Developer:** Claude (implementation/tests), Codex (orchestration/validation/review) · **Started:** 2026-12-17 · **Duration:** Same-day parallel batch; individual time not measured
- **Description:** As a manager or employee, I want to know whether a lookup succeeded so I can trust the status shown on the page.
- **Audit evidence:** Time-off initially displayed No pending requests even when the API had a request. Errors are swallowed there, and failed attendance panels can be rendered as empty. [Time-off queue](<../coffee_shop/app/(manager)/time-off/approval-queue.tsx>) · [Attendance panels](<../coffee_shop/app/(manager)/attendance/page.tsx>)
- **Dependencies:** CS-113 provides shared session recovery. Initial scope covers time off and the attendance approval and alert panels.
- **Detailed specifications:**
  1. Each panel presents a loading state until its response is known and shows an empty message only after a successful empty response.
  2. Authorization and transient load failures have distinct messages and a safe retry or recovery action.
  3. A failed panel leaves content from independent successful panels available.
  4. A later retry updates the affected panel and clears its stale error without losing the selected store or day.
- **Verification and edge cases:** Test a slow successful request, one failed panel out of several, session expiry, malformed payload, and a successful retry.

#### CS-117 — Validate and recover from invalid store and date filters

- **Feature:** [F31](./FEATURES.md#f31-weekly-schedule-view) / [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-12-17) — PR #82 (merged to main); Schedule and Attendance validate store/date filters against permitted stores with safe reset and genuine-empty handling; related defect BUG-117 (blocking-route declaration) fixed. Delivered in the CS-115/116/117/BUG-111 parallel batch, independently validated.
- **Developer:** Claude (implementation/tests), Codex (orchestration/validation/review) · **Started:** 2026-12-17 · **Duration:** Same-day parallel batch; individual time not measured
- **Description:** As a manager, I want invalid filters explained so an old bookmark cannot make active stores look empty.
- **Audit evidence:** The demo returned an ordinary empty schedule and attendance view for an unknown store. A malformed attendance date produced a generic load error. [Schedule filters](<../coffee_shop/app/(manager)/schedule/page.tsx>) · [Attendance filters](<../coffee_shop/app/(manager)/attendance/page.tsx>)
- **Dependencies:** CS-031 and CS-075. Share week normalization with CS-118 where appropriate.
- **Detailed specifications:**
  1. Schedule and Attendance check a requested store against the current tenant's selectable stores. A missing or retired store shows a recovery action using only permitted stores.
  2. Malformed, impossible, and out-of-range calendar dates are identified next to the filter with a safe reset.
  3. A valid store or date selection is preserved when its companion filter is corrected.
  4. A successful query for a valid store and date with zero rows still shows a genuine empty result.
- **Verification and edge cases:** Test old links, a renamed or retired store, negative and unknown IDs, leap dates, duplicate query fields, and a tenant with no stores.

#### CS-118 — Preserve the employee schedule week in the URL

- **Feature:** [F71](./FEATURES.md#f71-employee-self-service-surface-umbrella) · **Priority:** P1 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** As an employee, I want to share or reopen the week I selected so I can return to the same roster.
- **Audit evidence:** My Schedule stores the week in component state. It falls back to the current week when a URL contains a valid non-Monday date, while the manager view resolves the corresponding Monday. [Employee week view](<../coffee_shop/app/(employee)/me/schedule/schedule-view.tsx>) · [Week parsing](<../coffee_shop/app/(employee)/me/schedule/schedule-api.ts>)
- **Dependencies:** CS-072 and CS-089. Coordinate URL behavior with CS-113 and CS-130.
- **Detailed specifications:**
  1. Previous week, Next week, and date selection update the canonical week in the URL.
  2. Manager and employee dates resolve to the same tenant-local Monday for a given valid calendar date.
  3. Reload, Back, and opening a copied link restore the selected week. Invalid dates use a clear fallback.
  4. Existing in-app links and offline cache lookups continue to identify the same tenant, employee, and canonical week.
- **Verification and edge cases:** Test midweek input, year boundaries, tenant-local Sunday near UTC midnight, history navigation, and old valid week links.

#### CS-119 — Confirm time-off submissions and cancellations reliably

- **Feature:** [F72](./FEATURES.md#f72-availability--time-off--pto-intake) · **Priority:** P1 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** As an employee, I want a clear result when I request or cancel time off so I can tell whether the manager received it.
- **Audit evidence:** The form lacks an in-flight guard, cancelled requests can fail silently, and employee rows omit the manager's decision note. [Employee time-off form](<../coffee_shop/app/(employee)/me/time-off/time-off-form.tsx>)
- **Dependencies:** CS-074 and BUG-080. Reuse the recovery and load-state patterns from CS-113 and CS-116.
- **Detailed specifications:**
  1. An in-flight guard prevents duplicate UI submissions and shows progress on the active action.
  2. Successful submission or cancellation is announced and reflected in the list. A failed or uncertain action preserves the current input and provides a safe retry or status check.
  3. A cancellation racing with a manager decision shows the current request status and explains the outcome.
  4. The employee sees a decision note when present and the tenant-local 14-day minimum on the request form.
- **Verification and edge cases:** Test repeated clicks, a dropped response after a write, a failed cancellation, the day-14 boundary, and concurrent approval and cancellation.

#### CS-120 — Provide an unscheduled clock-in fallback when no approver is available

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) / [F71](./FEATURES.md#f71-employee-self-service-surface-umbrella) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As an employee starting unscheduled work, I want a supported path when nobody is available to approve the clock-in so the attempt can be reconciled.
- **Audit evidence:** The demo returned zero eligible managers. The employee dialog stops at Contact your manager and provides no in-app resolution. [Clock dialog](<../coffee_shop/app/(employee)/clock/clock-controls.tsx>) · [Approver eligibility](./db/migrations/versions/0061_scheduled_managers.py)
- **Dependencies:** CS-075 and CS-112. Agree the fallback assignment policy with operations before implementation.
- **Detailed specifications:**
  1. When no eligible manager is available, present the configured fallback review route and state whether the punch was recorded.
  2. If a chosen manager becomes unavailable before submission, refresh the available options or route to the configured fallback with clear feedback.
  3. A fallback request reaches an authorized queue in the same tenant and retains the original punch timestamp and its unresolved status.
  4. Retrying the same attempt produces one reviewable punch and one approval item.
- **Verification and edge cases:** Test an empty list, an approver leaving mid-flow, an overnight shift, a timeout after capture, and an unavailable fallback.

#### CS-121 — Guide employees to the next valid time-clock action

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As an employee, I want the time clock to show my active shift and the next action so I can clock in, take a break, and clock out accurately.
- **Audit evidence:** The current screen enables clock-in, clock-out, start break, and end break together whenever a shift is selected. [Time-clock actions](<../coffee_shop/app/(employee)/clock/clock-controls.tsx#L81>)
- **Dependencies:** CS-075. Use the approval state defined by CS-112 and fallback behavior from CS-120.
- **Detailed specifications:**
  1. The time clock shows the authoritative state for the selected shift and identifies the active shift by store name and local time.
  2. The UI offers actions appropriate to a not-started, working, on-break, or completed state and explains unavailable actions.
  3. A conflicting or stale action refreshes the clock state and reports why the action was refused. The backend guards the same transition rules.
  4. An open overnight shift remains available across midnight. Finishing one shift exposes the appropriate next shift without changing a pending choice silently.
- **Verification and edge cases:** Test repeated clicks, simultaneous requests from two devices, two shifts on one day, stale data after refresh, and switching between scheduled and unscheduled work.

#### CS-122 — Let managers resolve missing and unlinked punches

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want to complete or link an incomplete attendance record so the day can be reconciled with an audit trail.
- **Audit evidence:** Correct punch is offered only for an existing punch with a shift ID. A missing clock-out or unlinked punch has no action from the attendance row. [Attendance row actions](<../coffee_shop/app/(manager)/attendance/board-details.tsx#L26>)
- **Dependencies:** CS-111 and CS-112. Reuse the existing attendance audit and tenant authorization mechanisms.
- **Detailed specifications:**
  1. An eligible manager can add a missing punch to the correct employee, shift, and business day through an explicit exception action.
  2. An unlinked punch can be associated with a valid assignment or reviewed as unscheduled according to the agreed review policy.
  3. The manager reviews the timestamp, association, reason, and before-and-after effect before approval. Approved changes append auditable records.
  4. Duplicate, stale, or cross-tenant operations are rejected without changing the effective record.
- **Verification and edge cases:** Test missing in and out punches, unlinked breaks, overnight work, pre-existing raw punches, and a concurrent manager action.

#### CS-123 — Preview published-shift conflicts before approving time off

- **Feature:** [F72](./FEATURES.md#f72-availability--time-off--pto-intake) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want to know what shifts an approval affects so I can plan coverage and resolve conflicts deliberately.
- **Audit evidence:** The queue reports only a count after approval and tells the manager to re-publish. It provides no affected-week links or persistent follow-up. [Time-off queue](<../coffee_shop/app/(manager)/time-off/approval-queue.tsx#L37>)
- **Dependencies:** CS-074, CS-078, and CS-115. Coordinate the publication action with CS-114.
- **Detailed specifications:**
  1. Before approval, show employee name, leave dates, and each affected published shift with store name, local time, and a schedule link.
  2. Approval rechecks conflicts. A material change since review requires confirmation of the new impact.
  3. An approved request that still conflicts remains visible as a follow-up with the affected store and week until rescheduling resolves it.
  4. The manager can record a decision note and the employee can see the result. Published shifts remain in place until a separate schedule update is approved.
- **Verification and edge cases:** Test leave spanning several weeks and stores, an overnight shift, a concurrent publication, zero conflicts, and a denied request.

#### CS-124 — Preserve availability drafts and support withdrawing a pending proposal

- **Feature:** [F72](./FEATURES.md#f72-availability--time-off--pto-intake) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As an employee, I want to revise or withdraw a proposed weekly pattern without losing my work or changing active availability unexpectedly.
- **Audit evidence:** Changing Effective from reloads the weekly pattern and replaces local edits. A pending request blocks a replacement and there is no withdrawal action. [Availability form](<../coffee_shop/app/(employee)/availability/availability-form.tsx>) · [Pending constraint](./db/migrations/versions/0062_availability_approval.py#L30)
- **Dependencies:** CS-073 and the existing availability approval workflow. Reuse CS-113 for expired sessions.
- **Detailed specifications:**
  1. Active availability and the proposed pattern have distinct labels, dates, states, and weekly windows.
  2. Changing effective dates while edits exist preserves the draft or asks the employee before replacing it. Defaults use the tenant's local date.
  3. The employee can withdraw their own pending request and submit a replacement. A decision race reports the final state and preserves valid active availability.
  4. Overlaps, invalid effective ranges, and overnight boundaries identify the affected date or window. Manager approval remains the event that activates a proposal.
- **Verification and edge cases:** Test date changes with unsaved edits, multiple daily windows, an overnight window, cross-tenant isolation, and withdrawal racing approval.

#### CS-125 — Post an open shift from the manager schedule

- **Feature:** [F75](./FEATURES.md#f75-open-shift--shift-swap-marketplace) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want to post an available shift from its store and week so eligible employees can claim it.
- **Audit evidence:** The employee claim screens and manager approvals exist, while vacancy posting has an API and no manager entry point. Reservation expiry requires a scheduled job. [Vacancy API](./api/app.py#L768) · [Expiry runbook](./docs/deployment/cs079-expiry-runbook.md)
- **Dependencies:** CS-079 and CS-078. Production use of approval-mode reservations depends on a verified expiry job.
- **Detailed specifications:**
  1. An authorized manager can start vacancy posting from the relevant published store and week, review the shift and claim mode, and confirm the posting.
  2. The schedule confirms that a vacancy is open and links to its claim state. Eligible employees see the same shift in Open shifts.
  3. An invalid, stale, or already-posted vacancy returns a specific recovery action. Repeating a successful request does not create another posting.
  4. A concurrent claim or expiry updates both manager and employee views, with outcomes displayed for the affected request.
- **Verification and edge cases:** Test simultaneous posting and claiming, stale published revisions, expiry with no new claims, and a failed posting with a retry.

#### CS-126 — Add browser acceptance tests for core manager and employee journeys

- **Feature:** [F30](./FEATURES.md#f30-manager-facing-web-ui-umbrella) / [F71](./FEATURES.md#f71-employee-self-service-surface-umbrella) / [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) / [F74](./FEATURES.md#f74-schedule-review-edit--publish-workflow) · **Priority:** P1 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As the team maintaining the scheduler, we want browser-level checks for core workflows so failures in real navigation and interaction are caught before release.
- **Audit evidence:** All 47 UI tests passed during the audit while live checks still found missing navigation, ambiguous empty states, and session loss. [Current UI test command](../coffee_shop/package.json#L10)
- **Dependencies:** CS-030 and CS-071. Build the fixture and runner alongside CS-111–CS-114, then add coverage as each lands.
- **Detailed specifications:**
  1. A repeatable browser harness starts against isolated synthetic data with linked manager and employee accounts.
  2. The suite covers employee clock-in through manager correction, draft review through publication, and employee request through manager decision.
  3. Fault scenarios assert behavior for session expiry, failed loads, genuine empty results, stale approvals, and competing managers.
  4. At least one employee and one manager journey run at phone width with keyboard navigation assertions and failure artifacts.
- **Verification and edge cases:** Verify independent reruns, test separation, back/refresh behavior, and equivalent browser tests for overnight or timezone-sensitive cases where relevant.

#### CS-127 — Start a manager draft from an empty week

- **Feature:** [F74](./FEATURES.md#f74-schedule-review-edit--publish-workflow) / [F12](./FEATURES.md#f12-langgraph-state--schedule-generation-graph) / [F31](./FEATURES.md#f31-weekly-schedule-view) · **Priority:** P1 · **Size:** L
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** As a manager, I want a clear way to start the schedule for a store and week when there is no draft so I can complete weekly planning from the app.
- **Audit evidence:** The live current week displayed No schedule for this week with no action to start a draft. [Empty schedule view](<../coffee_shop/app/(manager)/schedule/page.tsx#L147>)
- **Dependencies:** CS-015, CS-031, and CS-077. Confirm which generation inputs and operations are available in the target environment.
- **Detailed specifications:**
  1. A manager viewing a valid empty store-week sees the supported next action, with store and week already selected.
  2. Where generation is configured, the app submits a deduplicated draft request and surfaces progress, completion, actionable missing inputs, or infeasibility.
  3. A completed run opens the corresponding draft and preserves the selected week. Duplicate clicks and refresh recover the same in-flight run.
  4. Where generation is unavailable, the page explains the approved operational path. A published schedule remains available during failed runs or regeneration.
- **Verification and edge cases:** Test no stores, missing forecast or roster inputs, infeasibility, cancelled or failed runs, repeated requests, and an existing live publication.

### P2 — Improve clarity and reduce repeat work

#### CS-128 — Remove inactive manager navigation entries

- **Feature:** [F30](./FEATURES.md#f30-manager-facing-web-ui-umbrella) · **Priority:** P2 · **Size:** XS
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Description:** As a manager, I want every visible navigation entry to open a working destination so I can find available features confidently.
- **Audit evidence:** Rules and Forecast look like navigation items beside working links but render as static text. [Manager navigation](<../coffee_shop/app/(manager)/layout.tsx#L38>)
- **Dependencies:** CS-030. Restore links when the relevant CS-033 and CS-034 browser surfaces are available.
- **Detailed specifications:**
  1. Inactive Rules and Forecast labels are removed from manager navigation.
  2. Every displayed entry reaches a working destination for the current role.
  3. Desktop and mobile menu order and keyboard traversal remain coherent after the removal.
  4. Later features expose links only when their destination is ready for the relevant role.
- **Verification and edge cases:** Test manager navigation on both viewport widths with the corresponding features unavailable.

#### CS-129 — Keep station coverage accurate when schedule filters are applied

- **Feature:** [F31](./FEATURES.md#f31-weekly-schedule-view) / [F26](./FEATURES.md#f26-coverage_rules--labor_rules-reconciliation-check) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** As a manager, I want station staffing counts to describe the full roster even when I filter the grid to one role so I can judge coverage correctly.
- **Audit evidence:** Station coverage is calculated from the filtered shifts, which can make a filtered roster appear understaffed. [Coverage calculation](<../coffee_shop/app/(manager)/schedule/page.tsx#L75>)
- **Dependencies:** CS-031 and F26 coverage semantics.
- **Detailed specifications:**
  1. Changing the role filter filters visible assignments while the station coverage summary still uses all assignments in the selected roster version.
  2. The summary states which store, week, and roster version it represents.
  3. A filtered grid with no matching shifts identifies that filter state, and stations that truly have no staff still show as uncovered.
  4. Switching from draft to published recomputes coverage for the selected version.
- **Verification and edge cases:** Test a station staffed by a role excluded from the grid, no role filter, uncovered stations, and a different published roster.

#### CS-130 — Open the affected week from employee schedule notices

- **Feature:** [F71](./FEATURES.md#f71-employee-self-service-surface-umbrella) / [F74](./FEATURES.md#f74-schedule-review-edit--publish-workflow) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** As an employee, I want a schedule notification to take me directly to the relevant week so I can check my shifts quickly.
- **Audit evidence:** Publish notices present an internal store number and a week without a schedule link. [Employee notices](<../coffee_shop/app/(employee)/me/notifications/notice.tsx#L60>)
- **Dependencies:** CS-072, CS-078, and CS-118.
- **Detailed specifications:**
  1. Each publication notice shows the store name and a link to the exact employee schedule week.
  2. If the store name is unavailable, the notice uses a clear fallback label and the link still opens the week.
  3. The destination explains the published schedule or current state for the employee's own assignments. Stale notices resolve gracefully.
  4. Unread and read state remain accurate when navigating or returning from the schedule.
- **Verification and edge cases:** Test multiple stores, notices for old weeks, renamed stores, missing names in legacy data, and a schedule where the employee's shift was removed.

#### CS-131 — Separate offline schedule views from an empty published week

- **Feature:** [F71](./FEATURES.md#f71-employee-self-service-surface-umbrella) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** As an employee, I want to know whether my schedule is current, cached, or unavailable so I can make reliable plans.
- **Audit evidence:** An unavailable result renders a load message alongside seven No shifts cards. [Employee schedule states](<../coffee_shop/app/(employee)/me/schedule/schedule-week.tsx#L8>)
- **Dependencies:** CS-072 and CS-113. Reuse the recovery state from CS-116 where it fits.
- **Detailed specifications:**
  1. A successful zero-assignment response shows a clear empty-week message.
  2. An unavailable week exposes a retry or session recovery action without rendering misleading empty day cards.
  3. A usable cache shows its last-updated timestamp and store names where present. Returning online can refresh the selected week.
  4. An explicit access denial or identity mismatch cannot display cached roster data.
- **Verification and edge cases:** Test airplane mode with and without a cache, stale data, corrupted storage, access denial, and successful recovery in the same week.

#### CS-132 — Use date and AM/PM time controls for shift and punch edits

- **Feature:** [F74](./FEATURES.md#f74-schedule-review-edit--publish-workflow) / [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want to enter a date and time with familiar controls so I can edit shifts and punches without typing a UTC offset.
- **Audit evidence:** The draft editor and attendance correction show AM/PM, but both require a single date, time, and offset string. [Timestamp entry](../coffee_shop/app/timestamp-input.ts)
- **Dependencies:** CS-077, CS-075, and CS-111. Preserve the existing timestamp API contract.
- **Detailed specifications:**
  1. Draft edits and punch corrections offer labeled date and AM/PM time controls with the tenant or store time zone visible.
  2. The app maps wall time to the correct instant. A skipped DST time gets an actionable validation message, and a repeated hour offers a choice between both occurrences.
  3. Existing timestamps load without changing their instant. Overnight starts and ends allow different dates.
  4. Request payloads continue to use timezone-aware timestamps. Before-and-after review and error feedback use readable local times.
- **Verification and edge cases:** Test noon, midnight, cross-midnight shifts, both occurrences of the fall-back hour, the spring-forward gap, and editing an unchanged existing timestamp.

#### CS-133 — Make attendance exceptions usable on phones and by keyboard

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager reviewing attendance on a phone, or an employee using the clock by keyboard, I want controls I can reach without losing my place.
- **Audit evidence:** Manager correction actions sit in the final column of a horizontally scrolling attendance table. Clock dialog focus behavior still needs interactive verification. [Attendance table](../coffee_shop/app/attendance-table.tsx#L13) · [Clock dialog](<../coffee_shop/app/(employee)/clock/clock-controls.tsx#L105>)
- **Dependencies:** CS-075, CS-111, and CS-120. Add regression coverage under CS-126.
- **Detailed specifications:**
  1. At phone widths, a manager can identify an attendance exception and open its review action without horizontal navigation through all columns.
  2. The dense desktop view keeps useful employee, store, date, and status context while actions remain reachable by keyboard.
  3. The employee clock dialog has a meaningful initial focus, predictable tab order, Escape dismissal when safe, and focus return to its trigger.
  4. Review errors and approval results are visible and announced through accessible status feedback.
- **Verification and edge cases:** Verify at representative phone widths, 200% zoom, keyboard-only operation, and with a screen reader. Check long employee and store names.

#### CS-134 — Add a manager work queue for pending decisions and exceptions

- **Feature:** [F30](./FEATURES.md#f30-manager-facing-web-ui-umbrella) / [F72](./FEATURES.md#f72-availability--time-off--pto-intake) / [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) / [F75](./FEATURES.md#f75-open-shift--shift-swap-marketplace) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want one place to see what needs attention across my stores so routine approvals do not get missed.
- **Audit evidence:** The landing screen lists store metadata, while time off, availability, open shifts, and attendance exceptions live in separate screens. [Manager dashboard](<../coffee_shop/app/(manager)/dashboard/page.tsx#L33>)
- **Dependencies:** CS-115 and CS-116. Incorporate review states from CS-112 and CS-123 when available.
- **Detailed specifications:**
  1. The manager landing screen shows counts for time off, availability, open-shift claims, and attendance exceptions with tenant-appropriate store context.
  2. Each count opens the relevant queue with an appropriate store/status filter or links to the specific item.
  3. A partial service failure marks the affected count unavailable and lets the other counts remain visible. A real zero has a distinct display.
  4. After a decision, the count and queue reconcile on refresh and remain scoped to the manager's authorized tenant.
- **Verification and edge cases:** Test multiple stores, empty and unavailable queues, a decision made from a second manager's session, and a manager without stores.

#### CS-135 — Require deliberate credential entry and link expiry warnings to renewal

- **Feature:** [F77](./FEATURES.md#f77-certification--work-permit-expiry-tracking) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** As a manager, I want to confirm the employee before adding credentials and open a renewal from its warning so I avoid entering evidence against the wrong person.
- **Audit evidence:** The credentials page defaults to the lowest employee ID and exposes a form immediately. Expiry warnings do not carry the manager into the relevant employee and renewal context. [Credential selection](<../coffee_shop/app/(manager)/credentials/page.tsx#L18>)
- **Dependencies:** CS-082. Use consistent tenant-local date handling and session recovery.
- **Detailed specifications:**
  1. A new credential starts with deliberate employee selection and the form shows the selected employee's name before submission.
  2. An expiry warning opens that employee's relevant credential and renewal context within the same tenant.
  3. Invalid or inverted dates receive field-level guidance. The UI explains the date the credential stops being valid.
  4. An expired session or rejected write keeps the form available for correction and clearly describes the result.
- **Verification and edge cases:** Test the oldest employee ID, shared employee names, stale employee links, boundary expiry dates, duplicates, and cross-tenant navigation.

---

## P0 — Blockers (nothing downstream runs without these)

### CS-001 — Validate weather×sales join & record Open-Meteo license
- **Feature:** [F1](./FEATURES.md) · **Priority:** P0 · **Size:** S
- **Status:** ✅ Done (2026-11-11) — all 5 validation checks PASS
- **Developer:** Unassigned · **Started:** 2026-11-11 · **Duration:** ~0.5d (actual)
- **Description:** The weather pipeline is built (`data/build_weather_forecast.py`) and `data/weather_forecast.xlsx` exists. Close the two remaining items: spot-check the join and record the data license so this is never shipped commercially by accident.
- **Detailed specifications:**
  - Spot-check ≥20 random `Hourly_Sales_Weather` rows (9,231 total) against the source sales file — store, date, hour and sales value must match.
  - Confirm `Daily_Sales_Weather` has 543 rows × 3 stores with no date gaps across the sales window.
  - Verify `Weather_Codes` lookup is complete for every WMO code present in the data.
  - Write `ATTRIBUTION.md`: Open-Meteo, CC BY 4.0, **non-commercial only**, with the archive-api note (filename "forecast" is a misnomer — it uses historical reanalysis).
  - Hand the dependency list (`pandas`, `openpyxl`, `requests`) to CS-010 (F6) for pinning.
- **Delivered:**
  - `data/validate_weather_forecast.py` — re-runnable, read-only validator (checks A–E).
  - `VALIDATION.md` — PASS report (36 join rows checked, 543 daily rows continuous, 0 orphan codes, 0 out-of-window sales).
  - `ATTRIBUTION.md` — Open-Meteo CC BY 4.0 / non-commercial, archive-reanalysis note.
  - `requirements.txt` — pinned `pandas==3.1.1`, `openpyxl==3.1.5`, `requests==2.34.2` (CS-010 dep handoff now has a starting point).
  - Note: the validator lives in the `data/` dir next to the build script; **CS-006** (done) re-rooted the repo so both scripts are now under version control.

### CS-002 — Add roster scheduling fields
- **Feature:** [F2](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-11-12) — all 6 validation checks PASS (CS-003 folded in)
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** ~0.5d (actual)
- **Description:** Extend `coffee_shop_staff.xlsx` from identity-only to a schedulable roster.
- **Detailed specifications:**
  - Add typed columns: `role`, `skill_level`, `home_location_id`, `cross_location_eligible`, `is_key_holder`, `cash_authorised`, `fpc_holder`, `hourly_rate`, `enrolled_in_school`, `availability_persona`, `min_hours_week`, `max_hours_week`.
  - Map minor occupation restrictions to the `role` vocabulary (align with `FED-MINOR-1415-OCCUPATION`).
  - `location_id = store_id`; home location must be one of the 3 stores.
  - Validate: every active employee has role, home location, rate, and min/max hours; no min > max.
  - Output consumed directly by the solver (CS-016).
- **Delivered:**
  - `data/build_roster_fields.py` (deterministic, seed=42) + `data/validate_roster_fields.py` (read-only); `ROSTER_VALIDATION.md` PASS report.
  - **Naming reconciliation:** the FPC column is `food_protection_cert` (not the backlog's `fpc_holder`) to match the `NYC-FPC-COVERAGE` rule's own note; `skill_level==3` = peak-skill eligible (`COV-PEAK-SKILL`). CS-013/CS-016 should consume these names.
  - Values are legal (no minor is a key-holder/shift lead; minor weekly hours within NY caps) and solver-feasible per home store (≥3 key-holders, ≥2 skill-3 baristas, ≥4 FPC holders). Store floor/station counts used: LM(5)=6/4, HK(8)=6/4, Astoria(3)=4/3.
  - Persona→availability-window mapping deferred to CS-016a (the field is a label the solver interprets).

### CS-003 — Roster school-enrolment & multi-employer typed fields
- **Feature:** [F24](./FEATURES.md) (part of F2) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Done (2026-11-12) — folded into CS-002
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** incl. in CS-002
- **Description:** Make school enrolment a typed join key and add the multi-employer flag, so compliance rules evaluate cleanly.
- **Detailed specifications:**
  - Replace free-text "school enrolment" with `is_enrolled` (bool), `school_calendar_id` (FK to School_Calendar), `grade_band`.
  - Add `has_other_employer` (default `False`) to support `NY-MINOR-ALL-MULTIEMPLOYER`.
  - For the 3 employees aged 15 (`FED-MINOR-1415-OCCUPATION`), record parent/school certificate on file via the existing `Consent_Waivers` table.
  - Depends on CS-002; blocks CS-016.
- **Delivered:** `is_enrolled`, `school_calendar_id` (`NYC-DOE-2026-27`, blank iff not enrolled), `grade_band`, `has_other_employer` added in the same pass as CS-002. All 8 minors enrolled (HS); 1–2 flagged `has_other_employer` to exercise the multi-employer rule. Note: the existing `Consent_Waivers` WV-0001 (EMP-1033) already records that employee's certificate.

### CS-004 — Load NYC school calendar (multi-year)
- **Feature:** [F3](./FEATURES.md) + [F25](./FEATURES.md) · **Priority:** P0 · **Size:** S
- **Status:** ✅ Done (2026-11-12) — CS-007 merged into this delivery
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** ~0.5d (actual)
- **Description:** Load NYC public schools + federal/NY holiday calendars as effective-dated data covering the full forecast/back-test horizon.
- **Detailed specifications:**
  - Load school days, holidays and breaks for **2023–2028** (back-tests use 2023; forward planning runs ≥1 yr ahead).
  - Each row effective-dated so a later edit never silently re-classifies a past date.
  - Expose an `IN_SESSION` lookup by date; no `None` rows allowed for any date the solver can emit.
  - Replace the 2026-only `Holiday_Calendar` (11 rows) with the multi-year set.
  - Blocks minor-labor rule evaluation (CS-012) and the solver (CS-016).
- **Delivered:** `School_Calendar` now has 2,192 dated rows spanning 2023–2028, with `NYC-DOE-2026-27` retained for every enrolled-minor roster key, effective dates, daily `in_session` and `day_before_school_day` flags, source provenance, and 416 explicitly marked 2027–28 planning-assumption rows. `Holiday_Calendar` now has 144 separate US-Federal and NY-State holiday rows (same-date jurisdictional records retained). `data/build_school_calendar.mjs` regenerates the workbook data; `data/validate_school_calendar.mjs` verifies coverage, active-record uniqueness, roster-key compatibility, planning flags, and holiday provenance.
- **Review follow-up (2026-11-12):** a `/code-review` of the delivery was triaged. Added `data/validate_calendars.py` — an in-repo Python guard that runs **without** codex's `@oai/artifact-tool` (the `.mjs` scripts cannot run in plain Node/Python) and adds the full-date-coverage + row-count assertions the `.mjs` validator lacked; all 4 checks PASS against the committed data (2192 rows, 0 gaps/dups, FK resolves, 66 federal holidays present). Fixed two real-but-currently-latent source bugs: Election Day = first Tue **after** first Mon (previously first Tue — harmless in 2023–2028 since no Nov 1 is a Tuesday), and hardened `validate_school_calendar.mjs` (dynamic `getUsedRange()` + `actual==expected` row assertion + empty-cell handling). The `.mjs` edits are source-only — the committed xlsx is already correct, so **codex must re-run them on the next calendar change**. The FED/NY-STATE same-date duplication (66 rows) was kept by design (NY observes federal holidays; match by date).

### CS-005 — Closing-hours decision & operating-hours config
- **Feature:** [F4](./FEATURES.md) · **Priority:** P0 · **Size:** XS (decision) + S (config)
- **Status:** ✅ Done (2026-11-12) — suggested answer set adopted
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** ~0.5d (actual)
- **Description:** Settle the evening-hours business decision and encode per-store operating hours.
- **Detailed specifications:**
  - Decide: keep 10:30 PM close with minimum evening crew, **or** shorten hours (sales stop ~8–9 PM; Astoria opens 7 AM).
  - Record the decision and rationale in the Project Status doc.
  - Encode per-store open/close + 45 min pre-open / post-close in `coffee_shop_labor_standards.xlsx`.
  - Output bounds the solver's time horizon (CS-016).
- **Delivered:** Decision recorded in `docs/decisions/CS-005-closing-hours.md` (now Decided). Encoded via `data/apply_closing_hours.py`: LM(5)/HK(8) **06:00–21:00** (staff 05:15–21:45), Astoria(3) **07:00–20:30** (staff 06:15–21:15); Astoria open corrected 06:00→07:00 (data fix). No dead-hour evening crew (Q4=C). `Hours_Validation` hours-to-close recomputed. Solver time horizon (CS-016) now defined.

### CS-006 — Data directory location & git policy
- **Feature:** [F23](./FEATURES.md) · **Priority:** P0 · **Size:** S (re-root scope; was XS)
- **Status:** ✅ Done (2026-11-11)
- **Developer:** Unassigned · **Started:** 2026-11-11 · **Duration:** ~0.5d (actual)
- **Description:** The git repo was rooted one level too deep (`coffee-scheduler/`), leaving `data/`, the `coffee_shop/` Next.js app, and the status doc outside version control. Re-root the repo at `coffeeshop/` and set a data/PII git policy.
- **Resolution (chosen approach):**
  - **Re-rooted the repo at `coffeeshop/`** (`mv coffee-scheduler/.git .git`); history + the `CoffeeShop-Scheduler` remote preserved, prior files recorded as renames. (The symlink option was rejected — a symlink does not version-control files outside the old tree.)
  - **Absorbed `coffee_shop/`** by removing its throwaway inner `.git` (no remote, only the create-next-app scaffold commit); the Next.js app for F30–F35 is now tracked.
  - Added repo-root `.gitignore` (`.DS_Store`, `.pi/`, Python caches, node_modules/.next belt-and-suspenders) and a **real-PII policy**: synthetic `.xlsx` fixtures + scripts are tracked; real PII goes in `data/private/` (ignored) or `*.pii.*` / `*.real.xlsx`.
  - Added `data/README.md`; removed the misleading empty `coffee-scheduler/data/.gitkeep`; pointed docs at the repo-root `data/`.
- **Outcome:** one repo (`coffee-scheduler/`, `coffee_shop/`, `data/`) with the CS-001 scripts now under version control.

### CS-007 — Multi-year holiday calendar scope
- **Feature:** [F25](./FEATURES.md) · **Priority:** P0 · **Size:** S
- **Status:** ✅ Done (2026-11-12) — merged into CS-004
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** incl. in CS-004
- **Description:** Holiday calendar coverage matching the forecast horizon (companion to CS-004 for federal/NY holidays specifically).
- **Detailed specifications:**
  - Load federal + NY State holidays for 2023–2028, effective-dated.
  - Join to daily sales for back-test labelling (CS-011, CS-014).
  - Reconcile with the school calendar so no date is classified twice.
  - *Note:* may be merged into CS-004 if one calendar loader covers both; keep separate if sources differ.
- **Delivered:** Separate jurisdictional holiday rows now coexist with independent school-session records; consumers can identify a holiday without overwriting an NYCPS instructional-day classification.

---

## P1 — Core Phase 1

### CS-008 — Calibrate throughput, weather multipliers & targets
- **Feature:** [F5](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-12) — all 5 validation checks PASS
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** ~0.5d (actual)
- **Description:** Turn synthetic/assumed demand and cost parameters into calibrated, auditable values using the F1 weather join.
- **Detailed specifications:**
  - Calibrate throughput seconds/item for all 9 categories + per-transaction register overhead (currently overstated — no basket ID).
  - Derive weather multipliers `ADJ-RAIN`, `ADJ-COLD`, `ADJ-HEAT`, `ADJ-SNOW` from `Daily_Sales_Weather`.
  - Set target utilisation (85%), forecast quantile (P70), labour % targets, overtime budget.
  - Define a back-test window (e.g. last 4 weeks of the sales window) and acceptance band (≤±10% MAPE per category-hour).
  - Append every accepted change to `Calibration_Log` (id, table, row_key, planned/observed/proposed, sample period, approver).
  - Event multipliers are **out of scope** here — see CS-023 (F27).
- **Delivered:** `data/calibrate_standards.py` (generator) + `data/validate_calibration.py` (validator → `CALIBRATION_VALIDATION.md`). 14 `Calibration_Log` rows appended (auto-approved).
  - **Throughput:** filled the empty `units_per_labor_hour` (=3600/sec) for all 9; corrected the per-line register overhead **25s→19.58s** via estimated basket size B≈1.28 (the no-basket-id fix); capacity-anchored seconds against observed peak — modeled P95 peak (~3600s) fits floor capacity at 85% with large headroom, so scale=1.0 (seconds confirmed-feasible, not re-derived; POS has no service-time data). `basis`→CALIBRATED.
  - **Weather multipliers — derived but NOT applied.** The back-test (last 4 wks/store) showed the data-derived multipliers (RAIN 0.92, COLD 0.70, HEAT 1.15 n=6, SNOW n=0) **worsen** MAPE (~42% vs ~39% baseline): with only 6 months of Jan–Jun data, weather is confounded with season. Per the acceptance gate, assumptions were kept (basis stays ASSUMPTION), but the **metric→imperial unit bug in the condition text was fixed** (the thresholds were in mm/°C/cm while the data is °F/in). Derivations + rationale logged.
  - **Targets:** util 0.85 / P70 / labour% / OT / penalties confirmed (retained); logged.
  - **Known limits:** 6-month season-confounded weather signal; no service-time data (throughput capacity-anchored, not measured); no basket id (overhead amortized). A richer forecaster may revisit weather effects at CS-014.

### CS-009 — Product→category taxonomy ownership
- **Feature:** [F29](./FEATURES.md) (part of F8) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Done (2026-11-12) — F29 AC1–AC5 met; all 6 tests + taxonomy/calibration validators PASS; **BUG-002 closed**
- **Developer:** Unassigned · **Started:** 2026-11-12 · **Duration:** ~0.5d (actual)
- **Description:** Establish one versioned category taxonomy that forecaster, throughput table and explanation layer all read.
- **Detailed specifications:**
  - Add a `Product_Taxonomy` table (or versioned mapping sheet) linking `product_id` → `product_category` (9 categories).
  - Pin a version; the forecast contract (CS-010b), `Throughput_Standards`, and explanation layer reference that version.
  - Add a check that flags any category present in one consumer but missing in another.
  - Blocks/feeds CS-010b (forecast contract) and CS-014 (forecaster).
- **Delivered:**
  - `data/build_product_taxonomy.py` (idempotent generator) → `Product_Taxonomy` (80 rows: `product_id`→detail/type/category, version-stamped) + `Taxonomy_Meta` (version `TAX-2023H1-v1`, source `2023-01-01..2023-06-30`, counts) in `coffee_shop_labor_standards.xlsx`.
  - `data/validate_taxonomy.py` → `TAXONOMY_VALIDATION.md` (5 checks PASS, independent of the generator per D3).
  - `coffee-scheduler/test/test_taxonomy.py` — SDD/TDD: 6 stdlib tests tagged `spec: F29.ac#`, committed failing-first before the impl.
  - **BUG-002 fixed here:** `calibrate_standards.py` now **fails closed** (`assert_category_coverage`) on any sales category absent from `Throughput_Standards` (was silently scored 0 labor); `validate_calibration.py` gained an independent coverage check **F**. The cross-consumer check the spec asked for is exactly this guard.
  - Scope held to XS: the forecast contract (CS-012) and explanation layer consume the pinned version later; not built here.

### CS-010 — Author AGENTS.md + SKILL.md set
- **Feature:** [F6](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-26) — F6 acceptance criteria documented; root/agent guidance and all five shared skills completed; 5 offline documentation-contract tests pass; unittest suite passes (559 run, 84 gated skips); pytest suite passes (481 passed, 84 gated skips, 135 subtests); changed-file Ruff and `git diff --check` pass.
- **Developer:** Codex · **Started:** 2026-11-26 · **Duration:** ~1d (actual)
- **Description:** Flesh out the shared conventions and reusable procedures.
- **Detailed specifications:**
  - Root `AGENTS.md`: stack, layer split (n8n/LangGraph/LangChain/A2A/MCP), data rules, test commands.
  - Per-agent `AGENTS.md` for scheduler, labor_compliance, demand_forecast, staff_comms.
  - `SKILL.md` for `labor-rule-evaluation` (strictest-wins, effective dating, minor age-on-date), plus `synthetic-roster-generation`, `sales-weather-join`, `standards-calibration`, `agent-card-authoring`.
  - Build on the `requirements.txt` CS-001 already created (`pandas==3.1.1`, `openpyxl==3.1.5`, `requests==2.34.2`) — consolidate into `pyproject.toml` if desired, add any new deps, and define the project test command.
  - The repo-wide `.gitignore` and data/real-PII policy are already established by CS-006 (repo re-rooted at `coffeeshop/`; see `data/README.md`) — reference them rather than redefining.

### CS-011 — Author A2A Agent Cards & settle Payroll/HCM
- **Feature:** [F7](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** Implemented and validated on the CS-011/015 branch
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Versioned, authenticated Scheduler, Forecast, Labor Compliance and Staff Comms cards. The Scheduler invokes a separate ADK worker for deterministic forecasts. See the [operator contract](docs/sdd-cs011-cs015.md).
- **Detailed specifications:**
  - Real cards for Scheduler, Demand Forecast, Labor Compliance, Staff Comms (capabilities, auth, versioning per `agent-card-authoring`).
  - Placeholder cards for Inventory, Prep, Loyalty.
  - Payroll/HCM export runs through F16 n8n. CS-083 owns the reconciled artifact. Staff Comms starts with a template preview under this story; delivery and consent stay in CS-020.
  - Build one agent in a second framework to prove A2A interoperability.

### CS-012 — Demand Forecast output contract
- **Feature:** [F8](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-21) — `contracts/forecast.py` typed contract + fail-closed validators (F8.ac1–ac6), version-stamped JSON envelope/schema + golden example, and migration `0017` hardening the `forecasts` table (NOT NULL + interval CHECK + taxonomy/throughput FKs + soft-delete-aware live-key unique). 10/10 `test_forecast_contract.py` pass (incl. a DB-gated constraint test) and migration `0017` round-trips. Codex (dev) / Claude (plan, review, validate). Note: the `forecasts` table already existed from migration `0001`; CS-012 adds the typed interface + enforcement. Consumers: CS-016a (solver input) and CS-017 (category names via taxonomy version).
- **Developer:** Codex (dev) + Claude (plan/review/validate) · **Started:** 2026-11-21 · **Duration:** ~0.5d (actual)
- **Description:** Define the forecast interface so model choice is decoupled from consumers.
- **Detailed specifications:**
  - Schema: prediction by product category (per CS-009 taxonomy version), per hour, per store, with P70 point estimate and interval bounds.
  - Versioned; consumed by the solver (CS-016) and explanation layer (CS-017).
  - Document units, timezone, and null/holiday handling.

### CS-013 — Labor-compliance rule engine (core)
- **Feature:** [F10](./FEATURES.md) · **Priority:** P1 · **Size:** L
- **Status:** ✅ Done (2026-11-12) — `coffee-scheduler/compliance/engine.py`; unverified rules still bind, `claims_legal_accuracy` stays false until CS-021
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** The authoritative legality service: evaluates effective-dated rules with strictest-wins and exposes hard constraints to the solver and explanations to the LLM.
- **Detailed specifications:**
  - Strictest-wins resolution across overlapping effective-dated rules.
  - Cover: meal breaks, spread-of-hours (Part 146), Fair Workweek premiums & clopening (per-employer flag), ESSTA cover rule, FPC-on-site, minor hours/occupation computed from DOB on the shift date.
  - Expose a query API: given a proposed shift, return pass/fail + reason + any premium cost.
  - The solver and LLM never compute legality themselves.
  - Depends on CS-004 (calendar). Sub-stories CS-013a/b/c below.

### CS-013a — Rule_Eval_Log write path
- **Feature:** [F10](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-12) — append-only insert into Postgres `rule_eval_log` as `app_rw`; xlsx is not the write path
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Every rule evaluation is logged — no silent passes.
- **Detailed specifications:**
  - Append to `Rule_Eval_Log` in `coffee_shop_labor_rules.xlsx`: `eval_id, schedule_id, shift_id, employee_id, rule_id, result, premium_cost_usd, evaluated_at, agent`.
  - Write on both pass and fail.
  - Used by the explanation layer (CS-017) and audit.

### CS-013b — Waiver expiry evaluation on shift date
- **Feature:** [F10](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-12) — half-open waiver window; WV-0001 stops applying on 2027-06-26
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Re-check consent waivers against the actual shift date on every generation, not just at rule load.
- **Detailed specifications:**
  - For any rule `waivable_by_consent`, validate `Consent_Waivers.valid_from`/`valid_to` against the shift date.
  - Example: WV-0001 (EMP-1033, `NY-MINOR-1617-SCH-WINDOW`) expires 2027-06-26 — must stop applying after that date.
  - Expired waiver → rule applies as if no waiver.

### CS-013c — Coverage_Rules ↔ Labor_Rules fail-closed reconciliation
- **Feature:** [F10](./FEATURES.md) + [F26](./FEATURES.md) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Done (2026-11-12) — `reconcile_coverage` fails closed on a missing or non-blocking LAW citation. The VERIFIED-only CI gate stays with CS-021 / CS-022.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Description:** A coverage rule can never silently contradict a legal rule.
- **Detailed specifications:**
  - `Coverage_Rules.COV-FPC` = "LAW — see NYC-FPC-COVERAGE": engine fails closed if coverage and legal rule disagree on HARD vs SOFT.
  - CI / pre-commit check: any `Coverage_Rules` row marked `LAW` whose underlying legal rule is not `VERIFIED` (gates on CS-021) fails.
  - Flag any coverage constraint whose effective dates conflict with the legal rule's effective dates.

### CS-014 — Demand forecast model
- **Feature:** [F9](./FEATURES.md) · **Priority:** P1 · **Size:** L
- **Status:** ✅ Done (2026-11-23) — delivered via CS-014a/b/c (feature store `0019`, trained-model registry `0020`, WAPE acceptance gate); the forecaster is consumable by CS-016.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** Train and validate the statistical/ML forecaster that drives staffing need per hour.
- **Detailed specifications:**
  - Train on 6 months of 2023 sales joined with weather; output per CS-012 contract.
  - Handle data limits openly: no annual seasonality, no basket ID, no evening history.
  - Define and run a validation/backtest (reuse CS-008 window and acceptance band).
  - Produce per-category hourly forecasts with P70 + intervals.
  - No LLM in the numeric path.
  - Umbrella story — delivered via CS-014a/b/c below.

### CS-014a — Feature engineering & training dataset
- **Feature:** [F9](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-21) — `agents/demand_forecast/feature_build.py` builds a versioned, RLS-scoped `forecast_features` table (+ `feature_sets` registry; migration `0019`) from canonical Postgres: one 0-filled row per open store-hour × taxonomy category over Jan–Jun 2023, with calendar (holiday/school/dow), weather (temp/precip/rain/snow/bucket), and lag/rolling features, plus honest `low_history` per-cell masks and `has_basket_id`/`has_evening_history`/`has_annual_seasonality` provenance flags (all false). All derivation is pure-Python (unit-testable offline); SQL only loads inputs and persists. 17/17 `test_cs014a_feature_build.py` pass (10 offline unit + 7 DB-gated, rollback-only) covering F9.ac1–ac7 (`docs/sdd-cs014a.md`); migration `0019` round-trips. Claude (plan/dev/test). Unblocks CS-014b (now its only remaining dep besides CS-012, both done).
- **Accuracy-integrity review (2026-11-22)** — asked whether CS-014a can *maintain* accuracy. Verdict: planned-vs-built was clean (21/21 columns), but CS-014a defined **no accuracy target, baseline or regression guard**, so a feature change could silently degrade the forecaster with every gate green. Fixed: (1) `low_history` summed `items` (the target) across the whole window **including the 28-day holdout** while being consumed as a predictor — now scoped to dates before the holdout tail (`HOLDOUT_DAYS = 28`); on this data the scoped and unscoped flags are identical (44 store-hours, 3 flagged in both), so a structural leakage vector is closed at no accuracy cost; (2) `revenue` is target-derived and now barred from any trainer by test; (3) holiday reads scoped to `US-FED`/`NY-STATE` (verified no current value change — their union is the only jurisdiction set); (4) the `items_roll_7d_same_hour` semantics (≤7 same-hour *observations*, not a calendar window, not same-weekday) are documented and the truncation is now tested. Feature version bumped to `forecast-features-v2`. **Accuracy is now a guarded property:** `reports/forecast_accuracy_baseline.json` pins the holdout floor (WAPE 54.14%, pinball@P70 1.02817, P70 hit 0.7598, interval coverage 0.7842, median per-group MAPE 71.5% over 11,088 scored rows / 396 groups) and `test/test_forecast_accuracy_baseline.py` fails on drift — verified to bite (a deliberately under-fit model regressed pinball to 1.333 and failed). The measurement reproduces the CS-014c rolling-origin report exactly on every shared metric. F9.ac23–ac26 (`docs/sdd-cs014a.md`). This does **not** meet the F5 ≤10% per-group MAPE band, which remains a metric mismatch pending the decision in [`docs/decisions/CS-014b-acceptance-metric.md`](./docs/decisions/CS-014b-acceptance-metric.md).
- **Developer:** Claude (plan + dev + test) · **Started:** 2026-11-21 · **Duration:** ~0.5d (actual)
- **Description:** Assemble the model-ready dataset from sales × weather × calendar.
- **Detailed specifications:**
  - Join `Hourly_Sales_Weather` (CS-001) with the category taxonomy (CS-009) and the school/holiday calendars (CS-004/CS-007).
  - Engineer features: hour-of-day, day-of-week, holiday/school flag, weather vars, rolling demand, store id.
  - Encode the known gaps as explicit features/masks: no evening history, no basket ID, 2023-only.
  - Output a versioned feature table the trainer and backtester both read.

### CS-014b — Model selection & training
- **Feature:** [F9](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-21) — CS-014b adds deterministic NumPy-only empirical-quantile and linear-quantile-regression training, validation pinball selection, and a versioned tenant-scoped model registry in migration `0020`. The selected model is bound to its feature version, emits contract-valid interval forecasts, and is covered by F9.ac8–ac13 unit and rollback-only database tests.
- **Reopened (2026-11-22)** after the CS-014c backtest failed the F5 accuracy gate (0/396 groups within ≤10% MAPE, median 71.5%; P70 hit 76%, P10–P90 coverage 78%). Added a deterministic count-shrinkage candidate (`shrunk_empirical_quantile`, `F9.ac21–ac22`; 9/9 tests — 8 offline unit + 1 rollback-only DB lifecycle — pass locally against live Postgres). Measured on the seeded 2023-H1 validation split: linear quantile regression stays selected (pinball 0.965) and shrinkage is neutral on the empirical family (1.199 vs 1.198), so within-NumPy tuning does not materially move accuracy. Honest finding + recommendation (WAPE + pinball + coverage, not per-group MAPE) in [`docs/decisions/CS-014b-acceptance-metric.md`](./docs/decisions/CS-014b-acceptance-metric.md). CS-014c stays blocked and the forecaster is not fed to CS-016 until a count-valid gate is ratified and met. Claude (dev + tests) · Codex (independent test/review).
- **Description:** Choose and train the statistical/ML forecaster that emits per-category hourly demand with intervals.
- **Detailed specifications:**
  - Evaluate ≥2 candidate approaches (e.g. gradient-boosted quantile regression vs. a classical time-series baseline).
  - Train per store (or with store as a feature) to produce P70 point + interval bounds per the CS-012 contract.
  - No annual seasonality assumed (6-month window); document the choice and its limits.
  - Persist a versioned model artifact + the feature version it was trained on.

### CS-014c — Backtest & validation
- **Feature:** [F9](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** Implementation validated; acceptance gate failed (2026-11-21). F9.ac14–ac20 tests pass (18 focused, including rollback-only PostgreSQL); full CI-equivalent suite passes (358 passed, 16 skipped, 53 subtests); migration round-trip passes (3); Ruff/spec/review checks pass. The seeded PostgreSQL backtest of `cs014c-realdata-2023h1-v2` reports 0/396 store/category/clock-hour groups within the ≤10% MAPE band (371 failing, 25 unscorable); MAPE ranges 13.0%–228.76% (median 71.5%). P70 hit rate is 75.98%; P10–P90 coverage is 78.42%. Report: [`reports/forecast_backtests/backtest-cs014c-realdata-2023h1-v2.json`](./reports/forecast_backtests/backtest-cs014c-realdata-2023h1-v2.json). **Re-measured 2026-11-23** on the de-leaked `forecast-features-v2` dataset, because the original run predated the CS-014a `low_history` fix: every metric is unchanged to the last reported digit (n_total 11088, n_positive 5329, n_zero 5759), confirming the de-leak was numerically inert on this data. The stale v1 report was removed rather than kept beside it. **✅ Done — gate PASSES (2026-11-23).** The acceptance metric was ratified (`docs/decisions/CS-014b-acceptance-metric.md`) and the gate re-specified as volume-weighted WAPE plus calibration: overall WAPE **54.14%** ≤ 60% band; worst volume-gated group **79.0%** ≤ 85% band (13 of 27 groups above the 1000-unit floor, ~95% of demand; the 14 thin groups are reported as diagnostics, never gated); calibration drift P70 6.0pp and interval 1.6pp, both ≤ 8pp. Per-group MAPE is still reported but no longer gates. The gate fails closed if no group clears the floor and takes no caller override. **CS-014c is unblocked and the forecaster may now be consumed by CS-016.** · **Plan:** [`docs/plans/CS-014c-backtest-validation.md`](./docs/plans/CS-014c-backtest-validation.md) · **SDD:** [`docs/sdd-cs014c.md`](./docs/sdd-cs014c.md)
- **Developer:** Claude (implementation + tests) · Codex (independent test execution/review) · **Started:** 2026-11-22 · **Duration:** ~1d (est.)
- **Description:** Prove the forecaster meets the acceptance band before the solver consumes it. Implemented as `agents/demand_forecast/backtest.py` (pure helpers + DB orchestration + CLI) reusing `feature_build`, `model.train`/`predict`, the tenant data-access session, and `contracts.forecast`; no model-algorithm, contract, or migration changes.
- **Detailed specifications:**
  - Use the final 28 inclusive dates of the registered feature source window (currently 2023-06-03 through 2023-06-30), independent of wall-clock date. Treat each prediction as rolling-origin one-step-ahead: earlier actual hours may feed lag features; the target row's actual is scoring-only.
  - Require model training and model-selection validation windows to end before the holdout begins and require exact model/feature/taxonomy version binding.
  - Compare the full expected open store × category × hour key set against actuals and predictions; missing, duplicate, extra, malformed, or non-finite records fail closed.
  - Report MAPE for every store/category/clock-hour group using only nonzero actuals in the denominator. Include total, nonzero, and zero-actual counts; a group with no nonzero actuals is unscorable and fails the overall gate rather than disappearing.
  - Gate each scored store/category/clock-hour group's MAPE at ≤10%; an overall average cannot hide a failing group. Record P70 empirical hit rate (target 70%) and P10–P90 interval coverage (nominal 80%) separately, including all rows in both coverage denominators.
  - Write a schema-versioned JSON report tied to model version, feature version, taxonomy version, train/selection/holdout windows, forecast contract version, metric definitions, counts, per-group metrics, and gate outcome. Output must be atomic and never replace evidence for a different model version silently.
  - If any group misses the 10% band or is unscorable, preserve the honest failing report and return a failing gate; do not mark the forecaster ready for CS-016. Passing code tests alone does not waive a failing real-data result.

### CS-015 — LangGraph state & schedule-generation graph
- **Feature:** [F12](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** Implemented and validated on the CS-011/015 branch
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Orchestration that turns a request into a schedule end to end.
- **Detailed specifications:**
  - Nodes: gather inputs → call forecast (CS-014) → call compliance (CS-013) → run solver (CS-016) → present result.
  - LangChain wraps tools and prompt templates; LLM routes between tools, never generates numbers.
  - Define graph state schema and error/retry edges.
  - Return a draft with bounded retries, tenant-scoped checkpoint recovery, solver quality and compliance scope. Payroll/HCM export remains in F16.

### CS-016 — CP-SAT schedule solver
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** L
- **Status:** ✅ Done (2026-11-24) — delivered via CS-016a/b/c/d (typed input adapters, CP-SAT hard constraints, objective, runner/output); emits a legal, cost-aware weekly schedule.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** The deterministic heart: emits a legal, cost-aware weekly schedule.
- **Detailed specifications:**
  - Hard constraints: legality (via CS-013) and coverage.
  - Soft objectives: labour % target, 85% utilisation, overtime budget, cost targets.
  - Respect stations per store (LM/HK 4 stations/6 staff; Astoria 3/4) and fixed tasks.
  - **Enumerated inputs (explicit in code):** forecast output, roster, per-shift `Labor_Rules` eval, `Stations`, `Hourly_Demand`, `Throughput_Standards`, `Coverage_Rules`, `Fixed_Tasks`, `Shift_Rules`, `Cost_Targets`, `School_Calendar` joined to roster enrolment.
  - Output a reviewable schedule object consumed by CS-015 / CS-017.
  - Umbrella story — delivered via CS-016a/b/c/d below.

### CS-016a — Input assembly & data adapters
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-22) — Read-only, RLS-scoped adapters now assemble stores, rules, targets, throughput, roster calendars, and contract-valid forecast demand into one immutable `SolverInputs` boundary. Referential, category-throughput, school-calendar, hours, soft-delete, and tenant checks fail closed with typed table/key errors; offline and rollback-gated tests cover the adapter boundary.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Load and validate every enumerated solver input into typed model structures — nothing implicit.
- **Detailed specifications:**
  - Adapters for: forecast output (CS-012/CS-014), roster (CS-002), `Stations`, `Hourly_Demand`, `Throughput_Standards`, `Coverage_Rules`, `Fixed_Tasks`, `Shift_Rules`, `Cost_Targets`, `School_Calendar` joined to roster enrolment.
  - Fail fast on missing/!typed inputs with a clear message naming the table.
  - Produce one validated solver-input object; unit-test each adapter.

### CS-016b — Hard constraints (legality + coverage)
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-23) — CP-SAT now encodes pre-computed CS-013 legality, coverage, capacity, shift-rule, and home-location hard constraints behind named assumptions. It reports infeasibility through a readable assumption core, retains legal premium metadata, and is documented with deterministic offline and rollback-gated coverage.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Encode the must-hold constraints in CP-SAT.
- **Detailed specifications:**
  - Legality via CS-013 per-shift evaluation (no legality computed in the solver).
  - Coverage: min crew, key-holder open/close, FPC on site, peak-skill, break relief.
  - Stations per store (LM/HK 4 stations/6 staff; Astoria 3/4); `Shift_Rules` (min/max length, 30-min increments, max 5 consec days, 10h rest, no split shifts).
  - Infeasibility must surface the binding constraint(s), not a bare "infeasible".

### CS-016c — Soft objectives & cost function
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-23) — Added an integer-only, inspectable CP-SAT objective for labour cost, soft coverage shortfall, overtime, legal premiums, and sales-prior labour-percent breaches. The implementation carries slot and premium metadata from the hard model, records unavailable revenue priors as omissions, and is verified on synthetic feasible schedules plus a rollback-gated one-forward-day build; it does not claim a real full-week optimisation while BUG-072 and BUG-073 remain open.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Encode the weighted objective the solver optimises.
- **Detailed specifications:**
  - Terms: labour % target, 85% utilisation, overtime budget, cost targets (`Cost_Targets`).
  - Expose tunable weights; document the default weighting and trade-offs.
  - Include any premiums priced by CS-018 when solving re-plans.

### CS-016d — Solver runner, output object & tuning
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-24)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** `agents/scheduler/runner.py` now composes typed input assembly, legality adaptation, model and objective construction, CS-093's bounded deterministic solve, and pure decoding into frozen `ScheduleOutput` objects. The output carries sorted shifts, per-shift premium rule ids, labour and premium economics, omitted objective terms, and the whole `SolveResult`; it deliberately does not duplicate CP-SAT penalty-slack itemisation or write `rule_eval_log`. Offline coverage pins rounding reconciliation, empty feasible schedules, premiums, determinism, typed failure propagation, phantom employees, and omissions; one rollback-only forward-day database check exercises the integrated path.

### CS-021 — Compliance verification pass
- **Feature:** [F19](./FEATURES.md) · **Priority:** P1 (gate before any "legally accurate" demo) · **Size:** M
- **Status:** In progress. The canonical workbook has 23 `VERIFIED` rules, 7 `VERIFY` rules and 1 documented `ASSUMPTION`. The approved NYC supervision rule applies to the demo candidate. Production actual-supervision intake and remaining rule work are tracked in CS-021a–l. See the [evidence matrix](./docs/compliance/CS-021-evidence-matrix.md) and [remaining-rules plan](./docs/plans/CS-021-remaining-rules.md).
- **Developer:** Claude (implementation and tests), Codex (validation) · **Started:** 2026-11-28
- **Description:** Close the 9 `VERIFY` rows + 1 `ASSUMPTION` against primary sources (not memory).
- **Detailed specifications:**
  - Verify: `NY-SPREAD-10H`, `NY-MEAL-EARLY-LATE-START`, `NY-MEAL-EVENING`, `NY-CALLIN-HOSP`, `FED-MINOR-1415-OCCUPATION`, `NYC-FWW-CHANGE-PREMIUM`, `NYC-FWW-CLOPEN`, `NYC-ESSTA-NO-REPLACE`, `NYC-FPC-COVERAGE`.
  - `NY-TIPCREDIT-EXCLUDED` (assumption): attach a source or a written design-decision rationale.
  - Per rule: open the cited statute/regulation, confirm values, set `verification_status` + `verified_on`, fix any non-resolving `source_url`. **Promote only when the encoded meaning is both source-supported AND fully/correctly engine-evaluable** (no invented statutory interpretation of ambiguous edges).
  - Done so far: **`NY-MEAL-EVENING`** promoted (s162(3); contiguous/clipped/exact-second/DST-safe meal windows) — the only promotion. **`NYC-ESSTA-NO-REPLACE`** engine work round 3: generalized from `call_out_reason=='sick'` to a typed cause-free `Proposal.protected_leave` (appended last; strict bool validation), and now **fails closed (raises)** when cover is required with unknown/contradictory applicability instead of silently skipping — but **stays VERIFY** because no trusted runtime producer supplies the fact ([[CS-021h]]). **`NYC-FWW-CLOPEN`** consent-waiver guard: canonical `waivable_by_consent=FALSE` **and** the engine treats only `NYC-FWW-CLOPEN` as non-waivable-by-consent (invariant to a stale field); consent can no longer flip the FAIL to a waived PASS — this is **not** a priced-premium claim (premium unpriced, [[CS-021g]]). Bounded `labor_rule_templates` upgrade now covers **both** NY-MEAL-EVENING promotion and the NYC-FWW-CLOPEN waiver flip (`--cs021-template-upgrade`) + disposable-DB tests.
  - Open rows now tracked as actionable stories: [[CS-021a]] (`NY-CALLIN-HOSP`), [[CS-021b]] (`NYC-FWW-CHANGE-PREMIUM`), [[CS-021c]] (`FED-MINOR-1415-OCCUPATION`), [[CS-021d]] (`NYC-FPC-COVERAGE`), [[CS-021e]] (`NY-SPREAD-10H`), [[CS-021f]] (`NY-MEAL-EARLY-LATE-START`), [[CS-021g]] (`NYC-FWW-CLOPEN` $100 premium), [[CS-021h]] (`NYC-ESSTA-NO-REPLACE` trusted runtime producer). Each has repro, owner area, dependency and acceptance tests below.
  - Gates CS-013c and any demo claiming legal accuracy. The CS-022 gate applies to canonical LAW coverage.

### CS-021a — NY-CALLIN-HOSP multi-shift call-in pay with split attendance/basic-min rate
- **Feature:** [F10](./FEATURES.md)/[F19](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Open · **Owner area:** Labor Compliance (engine) + Scheduler/Payroll (input contract)
- **Dependency:** a typed call-in evidence contract on `Proposal` — report-for-duty, actual attendance span, the regularly-scheduled shift, and whether it is one/two/three shifts — supplied by the call-out/payroll workflow; `rate`-row selection scoped by jurisdiction/effective date (shares [[CS-021e]] floor selection).
- **Reproduction:** `compliance/engine.py` `hours_paid_min >= 3` handler (`_judge_rule`) models only the single-shift 3h floor and prices the whole amount at the employee's regular `hourly_rate`. 12 NYCRR §146-1.5 also sets 6h (two shifts) and 8h (three shifts) floors and pays the **unpaid balance at the basic minimum rate**, not the regular rate; attendance pay must not be double-counted by payroll.
- **Acceptance tests:** single/two/three-shift floors; short fixed vs irregular shift; report with no work; partial attendance; regular vs overtime attendance rate; missing rate fails closed; no tip-credit assumption introduced; replay yields one stable premium obligation identity (idempotent).

### CS-021b — NYC-FWW-CHANGE-PREMIUM tiered schedule-change premium matrix
- **Feature:** [F19](./FEATURES.md)/[F28](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Done (PR #68) · **Owner area:** Labor Compliance (engine)
- **Outcome:** The engine prices injected `ScheduleChangeEvent` records from the structured 3×3 matrix and emits one stable obligation per change. Malformed tiers or a missing record for a declared change fail closed. F19 AC17 covers the notice boundaries, employer coverage, consent, carve-outs, and quote deduplication.
- **Dependency:** The production posted-schedule baseline belongs to [[CS-078]] and [[CS-018]]/[[CS-079]] (F14/F74). The workbook row stays VERIFY pending evidence review.

### CS-021c — FED-MINOR-1415-OCCUPATION typed duty/equipment evidence
- **Feature:** [F19](./FEATURES.md)/[F24](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** ✅ Done (2026-12-05) — engine coverage shipped; rule stays VERIFY (activation tracked in [[CS-021i]]/[[CS-021j]]/[[CS-021k]]) · **Owner area:** Labor Compliance (engine) + Roster (F24 duty fields)
- **Outcome:** Migration 0050 binds duty evidence to the canonical tenant, store and station; solver, publication and claim eligibility consume the scoped evidence; `_role_eligibility` falls back to a conservative `Register`-only allow-list where no duty evidence is provisioned (fail-closed). The [CS-021c contract](./docs/sdd-cs021c.md) records the conservative fallback. `FED-MINOR-1415-OCCUPATION` **stays `verification_status = VERIFY`**: the engine covers it but promotion needs a trusted runtime producer and an approved equipment-classification catalog, which are now their own stories.
- **Deferred to follow-on stories (close-out 2026-12-05):** trusted runtime duty/equipment producer → [[CS-021i]]; approved real-device espresso/equipment classification catalog (29 CFR §570.33(e) vs §570.34(i)) → [[CS-021j]]; solver per-slot duty wiring → [[CS-021k]]. Until CS-021i + CS-021j land, the rule cannot promote.
- **Dependency:** typed duties/equipment per assignment (roster carries role **titles** only). Authoritative classification of espresso/coffee equipment under 29 CFR §570.33(e) vs §570.34(i) ("coffee grinders, automatic coffee machines" are permitted; "food grinders" are prohibited) — see [US DOL restaurant child-labor fact sheet 2A](https://www.dol.gov/agencies/whd/fact-sheets/2a-child-labor-restaurants).
- **Reproduction:** `_role_eligibility` decides on the role title via a conservative `Register`-only allow-list; it cannot distinguish a cashier-only shift from a mixed cashier/prep shift, and the Barista=barred rationale rests on a contested espresso reading.
- **Acceptance tests:** ages 13/14/15/16; cashiering-only vs mixed cashier/prep; permitted device vs prohibited equipment; unknown equipment fails closed; a shift assigned to multiple stations; expanding eligibility requires actual duty evidence, never a title alone.

### CS-021d — NYC-FPC-COVERAGE supervising cert-holder over operating intervals
- **Feature:** [F19](./FEATURES.md)/[F26](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** In progress · **Owner area:** Labor Compliance + Scheduler (interval assignments) + CS-022 reconciliation
- **Candidate:** Separate operations imports support planned checks and assessments of attested actual supervision. Actual reports include rule bounds, review digests and anonymous interval counts. Publication rechecks corrections after waiting for the evidence lock. The release gate requires the canonical LAW row and an exact supervision rule that applies in the tenant jurisdiction. Production intake still requires approval of the trusted operational source and historical bounds before canonical activation.
- **Dependency:** typed actual opening/closing intervals, per-interval assignments and absences, and a **supervising** certificate-holder flag (distinct from any cert flag). CS-022 effective-date reconciliation must use sourced bounds, not backdating the rule to erase the finding.
- **Reproduction:** `certified_staff_on_site >= 1` checks only that the evaluated crew contains ≥1 cert-holder — not the supervisor role, not continuous open-hours coverage. `effective_from = 2026-01-01` leaves the earlier portion of the unbounded `COV-FPC` validity uncovered (the CS-022 finding).
- **Acceptance tests:** station title or cert flag alone insufficient; supervisor hand-off; one-second gap fails; breaks/absence; end-exclusive boundaries; closed days; half-hour close; unknown credentials fail closed; soft-deleted/cross-tenant excluded; canonical CS-022 passes **only** for supported intervals.

### CS-021e — NY-SPREAD-10H workday grouping, scoped floor, premium identity
- **Feature:** [F10](./FEATURES.md)/[F19](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Open · **Owner area:** Labor Compliance (engine + snapshot loading)
- **Candidate outcome:** The engine, publication and claim paths use scoped workday evidence and a stable premium identity. Employer source approval and payroll reconciliation remain open.
- **Dependency:** a defined applicable workday with authoritative spans grouped by employee and workday; basic-minimum-rate selection by jurisdiction/establishment/effective date instead of `max()` of every stored `rate>=` floor; a downstream one-premium-per-workday obligation identity.
- **Reproduction:** `_read_snapshot` sets `wage_floor = max(...)` of every `rate>=` rule (no date/jurisdiction scope), and spread is not grouped and deduplicated by workday. Tests now cover the exact elapsed-time threshold and DST in both directions.
- **Acceptance tests:** exactly 10h vs one second over; split shifts incl. unpaid gaps; fall/spring DST; midnight/week boundary; stale/future/foreign rate rows ignored; ambiguous/missing floor fails closed; duplicate evaluation idempotent; employee serving two sites.

### CS-021f — NY-MEAL-EARLY-LATE-START meal placement
- **Feature:** [F19](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** ✅ Done (2026-12-05) — engine + migration 0054 shipped; rule stays VERIFY (activation tracked in [[CS-021l]]) · **Owner area:** Labor Compliance
- **Outcome:** Implements the approved Blue Coffee Shop meal policy for explicitly provisioned stores. The policy checks meal placement, consecutive work and local start and noon boundaries (F19.ac22, F19.ac27); only trusted provisioning can change a store's meal policy. See the [meal period contract](./docs/sdd-cs021f-meal-policy.md). Migration 0054 ships the schema but seeds **no** employer records, so the rule stays dormant until a store is provisioned.
- **Deferred to follow-on story (close-out 2026-12-05):** operational provisioning of the approved tenant/store scope in `store_meal_period_policies` (effective date + approval/source reference) **and** LS443 source confirmation of the §162(4) "midway" latitude → [[CS-021l]]. The ±1-hour company policy is an opt-in; the statewide rule stays VERIFY until LS443 confirms the interpretation. Shorter-meal exceptions need separate authorization and evidence.

### CS-021g — NYC-FWW-CLOPEN price the $100 clopening premium
- **Feature:** [F10](./FEATURES.md)/[F19](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Done (PR #69) · **Owner area:** Labor Compliance (engine) + Payroll (obligation identity)
- **Dependency:** a stable clopening-pair identity and pair-worked evidence (which qualifying two-day pair was actually worked), and a priced `$100`-per-instance obligation outcome. Round 3 already made consent unable to WAIVE the rule (canonical `waivable_by_consent=FALSE` + engine `NON_WAIVABLE_BY_CONSENT_RULES`), but the premium itself is unmodeled — so there is as yet **no priced premium** for consent to remove.
- **Reproduction:** `rest_hours_between_shifts >= 11` returns PASS/FAIL only; the §20-1231 `$100` per-instance premium (owed regardless of consent) is not emitted as a PREMIUM.
- **Acceptance tests:** exactly 11h; same-day pairs excluded; prior shift spanning midnight; DST; written request/consent present/absent (never removes pay); scheduled vs actually-worked context; repeated evaluation idempotent; refusal to infer that the premium was paid without evidence.

### CS-021h — NYC-ESSTA-NO-REPLACE trusted runtime protected-leave producer
- **Feature:** [F14](./FEATURES.md)/[F19](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Open · **Owner area:** Staff-comms / call-out workflow (producer) + Labor Compliance (contract)
- **Candidate outcome:** The restricted classification reader and manager-led call-out path are implemented. Production promotion awaits a source approved to supply cause-free facts.
- **Dependency:** a runtime path that derives `Proposal.protected_leave` (and `requires_employee_to_find_cover`) from **canonical leave/call-out records**, not from attacker-controllable request input — the AGENTS trust-boundary rule forbids request-selected authority. The engine contract and fail-closed behavior are already done; only the trusted producer + its integration regression are missing.
- **Reproduction:** `grep -rn "protected_leave" --include=*.py` shows the field is set only in tests; no production caller supplies it, so the safe/prenatal-leave protection never fires at runtime. (The legacy `call_out_reason=="sick"` path also has no production producer deriving a trusted sick flag.)
- **Acceptance tests (incl. an integration regression):** the call-out/leave producer sets `protected_leave` from a canonical leave record; a spoofed request value cannot set it; required-cover on a canonical protected leave FAILs end to end; an ordinary change PASSes; unknown/contradictory canonical facts fail closed; the leave cause never appears in outputs, logs, prompts or fixtures. **Promotion of `NYC-ESSTA-NO-REPLACE` to `VERIFIED` is gated on this story.**

### CS-021i — FED-MINOR-1415-OCCUPATION trusted runtime duty/equipment producer
- **Feature:** [F19](./FEATURES.md)/[F24](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Validated (2026-12-06) — producer + migration 0058 implemented and independently revalidated green; no roster recorded; rule stays VERIFY · **Owner area:** Roster / scheduling intake (producer) + Labor Compliance (contract)
- **Split from:** [[CS-021c]] (engine coverage Done 2026-12-05). The judge path reads duty/equipment evidence correctly; no production path **populates** it.
- **Candidate outcome (independently revalidated 2026-12-06):** `api/duty_evidence.py` takes only a canonical `assignment_id` (parsed by the draft-edit route's canonical parser), derives tenant from the scoped `app_rw` session and employee/store/station/date from the canonical assignment row, reads the canonical, effective-dated `station_duty_roster_*` source (migration 0058, written only by `station_duty_roster_ops`, bound to the station's canonical store, several devices per duty), resolves every equipment key through the CS-021j catalog on the assignment date, and writes evidence only through the `refresh_minor_duty_evidence` SECURITY DEFINER function (takes the shared evidence lock before reading the source, READ COMMITTED only, re-derives content, digest check, idempotent with a persisted-fact re-check, one-current exclusion, stale rows archived by a roster-change trigger). `minor_duty_ops` keeps its manual lineage-free path but restrictive row policies stop it mutating producer rows. `api.schedule_publish._check` refreshes before every draft-edit, publication and claim judgement; a **known** source whose refresh fails or whose evidence is not current FAILs the rule (no `Register` fallback), including read-only `app_ro` preflight; only a truly absent source keeps the fallback. Per-assignment provenance records shift/employee, evidence row, source version/digest and the exact catalog record per device (assignment refresh, publication, claim confirmation). See the [CS-021i contract](./docs/sdd-cs021i.md) (F19.ac37–ac50). **Revalidation (2026-12-06):** fixes Codex findings 1–5 and the provenance/multi-device reconciliation with failing-first regressions. **Second revalidation (2026-12-06, Codex 97d0):** a known incomplete/empty/conflicting/stale/drifted source never falls back to the `Register` title (judge, `app_ro` preflight with fact-level currency check, edit, publish, claim agree); the assignment refresh locks before reading the assignment and checks the provenance's evidence/station/date; provenance identity includes the exact local date; claim confirmation works on a 0057 schema and stays fail closed on a partial one (F19.ac45/46/49/50). **Independent revalidation (2026-12-06, Claude):** full review of the producer, migration, engine wiring and lifecycle hooks found no deficiencies; all gates green on a fresh CI reproduction — `scripts/ci/check_all_offline.sh` (all offline gates), a from-scratch migrate-then-seed DB (pg16 → `alembic upgrade head` 0058 → maven-demo ETL → `seed_rule_templates`) running the full `pytest test/` suite (1547 passed, 66 skipped, 545 subtests), the migration round-trip (8 passed), and the opt-in destructive 0058↔0057 claim-compat suite through PgBouncer (2 passed). **Remaining gap:** no canonical station duty roster is recorded for any tenant (none invented), so every install keeps the `Register`-only fallback.
- **Dependency:** a runtime path that derives typed per-assignment duty/equipment facts from **canonical roster records** (not role titles alone, not request input), landing in the migration-0050 duty-evidence tables that today only the `minor_duty_ops` role can provision. Follows the trust-boundary pattern of [[CS-021h]].
- **Reproduction:** the duty-evidence tables are unprovisioned on a stock install, so `_role_eligibility` falls back to the conservative `Register`-only allow-list and cannot distinguish a cashier-only shift from a mixed cashier/prep shift.
- **Acceptance tests (incl. an integration regression):** the producer sets duty/equipment facts from canonical roster data; a spoofed request value cannot set them; a mixed cashier/prep shift evaluates on real duties end to end; unprovisioned stores still fail closed to `Register`-only; expanding eligibility requires actual duty evidence, never a title alone. Partner to [[CS-021j]].

### CS-021j — Approved espresso/equipment child-labor classification catalog
- **Feature:** [F19](./FEATURES.md)/[F24](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** In review (candidate, 2026-12-06) — catalog contract + migration 0057 implemented; ships no approved records; rule stays VERIFY · **Owner area:** Labor Compliance (legal evidence) + Data
- **Candidate outcome:** The synthetic in-code device map is removed. Devices resolve only through the tenant-scoped, effective-dated `minor_equipment_classifications` catalog (migration 0057): each record carries the reviewed operation, the class, the reviewed equipment paragraph (only §570.34(i) for PERMITTED, §570.33(e) for RESTRICTED), an eCFR/DOL/Federal Register source URL and an approval reference. Unknown, unapproved, expired, future-only, conflicting or malformed entries resolve UNKNOWN and deny. Hardened after the first Codex validation (2026-12-06): ASCII-only key normalization (no Unicode compatibility folding), malformed in-memory rows deny with a typed reason and never raise, whitespace-only approval references and dates outside years 1–9999 are rejected in Python and PostgreSQL, and unrelated paragraphs such as §570.34(a) cannot clear a device. Second Codex validation fixes (2026-12-06): a record with a `None` operation code (or any `None` field) is `malformed_record`, and source URLs must be printable non-space ASCII on an allow-listed host — one pattern shared by the resolver and a named migration CHECK — so a control character such as U+001F can neither be stored nor clear a device if loaded. Awaiting independent re-validation. Only `equipment_catalog_ops` writes, append-only with close-once versioning. See the [CS-021j contract](./docs/sdd-cs021j.md) (F19.ac28–ac36).
- **Remaining evidence gap:** no approval reference exists for any device, so the catalog ships empty and every device-bound duty denies. Counsel must approve each device key (notably whether an espresso machine is an "automatic coffee machine" under §570.34(i)) before an operator records it.
- **Split from:** [[CS-021c]]. The shipped espresso/equipment mapping is **synthetic/illustrative**, not an approved encoding.
- **Dependency:** an authoritative classification of each coffee-shop device under 29 CFR §570.33(e) vs §570.34(i) ("coffee grinders, automatic coffee machines" permitted; "food grinders" prohibited) — see [US DOL restaurant child-labor fact sheet 2A](https://www.dol.gov/agencies/whd/fact-sheets/2a-child-labor-restaurants) — recorded with its source reference so it can be evidence-matrix gated.
- **Acceptance tests:** permitted device vs prohibited equipment classified from the approved catalog; unknown equipment fails closed; the catalog carries a source reference and effective date; the Barista=barred rationale rests on the approved encoding, not a contested reading.
- **Promotion of `FED-MINOR-1415-OCCUPATION` to `VERIFIED` is gated on this story + [[CS-021i]].**

### CS-021k — Solver per-slot duty wiring for minor occupation
- **Feature:** [F19](./FEATURES.md)/[F24](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Open · **Owner area:** Scheduler (CP-SAT candidate evaluation)
- **Split from:** [[CS-021c]]. The judge path evaluates per-slot duty evidence; the CP-SAT candidate path still uses the conservative role-title allow-list.
- **Dependency:** wiring per-slot duty/equipment evidence (from [[CS-021i]]) into CP-SAT candidate eligibility, so the solver proposes mixed-duty shifts only where real duties permit them. Does not gate rule promotion; improves solver fidelity once the producer exists.
- **Acceptance tests:** a candidate slot with provisioned permitted duties is schedulable for an eligible minor; a slot with prohibited equipment is not; absent duty evidence the solver stays conservative (`Register`-only); parity between solver eligibility and the judge path on the same evidence.

### CS-021l — NY-MEAL-EARLY-LATE-START store provisioning + LS443 confirmation
- **Feature:** [F19](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** Open · **Owner area:** Labor Compliance + DB provisioning operator
- **Split from:** [[CS-021f]] (engine + migration 0054 Done 2026-12-05).
- **Dependency:** (1) a trusted provisioning operator inserts the approved tenant/store scope into `store_meal_period_policies` with an **effective date** and an **approval/source reference** (F19.ac27 — only trusted provisioning may change a store's meal policy); (2) **LS443 source confirmation** of the §162(4) "midway" latitude, or the statewide rule stays a labeled bounded interpretation under the ±1-hour company-policy reading.
- **Reproduction:** migration 0054 seeds no employer records, so the meal-placement policy never activates; the statewide rule cannot promote without the LS443 reading.
- **Acceptance tests:** a provisioned store enforces meal placement with the recorded effective date; provisioning requires an approval/source reference; without LS443 confirmation the statewide `NY-MEAL-EARLY-LATE-START` stays VERIFY; shorter-meal exceptions require separate authorization/evidence. **Promotion of the statewide rule to `VERIFIED` is gated on the LS443 confirmation.**

### CS-022 — Coverage↔Law reconciliation CI check
- **Feature:** [F26](./FEATURES.md) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Done (2026-12-04) · GitHub requires the canonical check on pull requests to main
- **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Description:** Automated guard that the assumption-vs-law boundary stays clean (companion to CS-013c).
- **Detailed specifications:**
  - CI/pre-commit test: any `Coverage_Rules` row marked `LAW` whose legal rule isn't `VERIFIED` fails (depends on CS-021).
  - Flag effective-date conflicts between a coverage constraint and its legal rule.
  - The `maven-demo` candidate reconciles the approved exact NYC supervision rule with the coverage window beginning 2026-01-01 inclusive.
  - The workflow applies migrations, loads the canonical seed, runs the F26 contract tests, and reports the canonical gate's actual exit code. See the [development and test plan](./docs/plans/CS-022-development-and-test-plan.md).
  - GitHub enforces the [canonical check ruleset](https://github.com/jbaker7989/CoffeeShop-Scheduler/rules/28789552). Fresh and populated PostgreSQL runs passed. The [negative check](https://github.com/jbaker7989/CoffeeShop-Scheduler/actions/runs/47436028252/job/145401283910) rejected unverified canonical coverage.

---

## P2 — Needed for a credible demo

### CS-017 — Schedule explanation layer
- **Feature:** [F13](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Done (2026-11-27) — `agents/explanation/` read-only layer: `gather_evidence` reads a shift's `rule_eval_log` under `app_ro` RLS (live `judge()` fallback when the log is empty; taxonomy category names), and `explain_assignment` uses a **closed-vocabulary** grounding — the model may only select/order pre-computed `[rule_id] result — reason` fact lines; any non-verbatim line (invented rule_id/number/verdict) fails validation and falls back to deterministic rendering, so it cannot hallucinate. Anthropic seam (`claude-sonnet-5-5`, injected/stubbed, deterministic fallback with no API key); endpoint `GET /schedule/shift/{id}/explain` (owner/manager). Never claims legal accuracy. F13.ac1–ac7. Codex dev / Claude validate. Tests: `test_cs017_explanation.py` (7, incl. adversarial + judge-fallback + no-key), no real API call.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Plain-language, rule-cited explanations of schedule decisions.
- **Detailed specifications:**
  - LLM explains "why this person at this time" / "why no minor on close", each citing the specific rule/constraint ID from `Rule_Eval_Log` (CS-013a).
  - Reads taxonomy version (CS-009) for category names.
  - No new scheduling logic — explanation only.

### CS-018 — Call-out & swap workflow
- **Feature:** [F14](./FEATURES.md) · **Priority:** P2 · **Size:** L
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** The headline "smart" day-of capability: stateful call-out/swap with long waits, loops and manager approval.
- **Detailed specifications:**
  - Find eligible, legal cover (skills, hours, minor limits, key-holder/FPC coverage) via CS-013.
  - **Never** require a sick employee to find cover — cite `NYC-ESSTA-NO-REPLACE` by ID in the hard-stop branch (auditable).
  - Price `NY-CALLIN-HOSP` (lesser of 3 hrs or scheduled shift) into the cost objective on report-and-send-home; surface the premium to payroll via CS-019.
  - Produce a replacement candidate the manager approves.
  - Umbrella story — delivered via CS-018a/b/c below.

### CS-018a — Eligibility & legal-cover search
- **Feature:** [F14](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** ✅ Verified in candidate
- **Candidate outcome:** A manager-authorized read-only adapter returns bounded, ranked cover results. It accounts for the worker's weekly maximum across stores and local week boundaries. Codex verified 117 focused tests and 4 subtests on PostgreSQL 16. Workflow wiring and actions belong to CS-018b.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Find candidate replacements that are available and legal.
- **Detailed specifications:**
  - Rank candidates by skill match, hours headroom (min/max), home/cross-location eligibility, key-holder/FPC coverage.
  - Each candidate passes CS-013 legality for the specific shift (minor limits, rest, spread, etc.).
  - Return an ordered candidate list with the reason each was included/excluded.

### CS-018b — ESSTA no-replace hard-stop & approval loop
- **Feature:** [F14](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** The stateful LangGraph flow with long waits, loops and manager approval.
- **Detailed specifications:**
  - Never require a sick employee to find cover — the sick-out branch cites `NYC-ESSTA-NO-REPLACE` by ID and hard-stops self-replacement (auditable).
  - Long-wait nodes for staff SMS responses (via CS-020), with retries/loops over the CS-018a candidate list.
  - Manager approval gate before a swap is committed to the schedule.

### CS-018c — Call-in pay pricing & payroll surfacing
- **Feature:** [F14](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Price the call-in premium and route it to payroll.
- **Detailed specifications:**
  - On report-and-send-home, price `NY-CALLIN-HOSP` (lesser of 3 hrs or scheduled shift) into the cost objective (CS-016c).
  - Surface the premium to payroll via CS-019.
  - Log the premium against the shift in `Rule_Eval_Log`.

### CS-019 — n8n workflows
- **Feature:** [F16](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Triggers and plumbing; stateful logic stays in LangGraph.
- **Detailed specifications:**
  - Workflows: weekly forecast trigger, nightly POS sync, inbound SMS webhook, payroll/HCM export.
  - Export the workflows to `n8n/`.
  - Event-driven uplift (`ADJ-EVENT-LOCAL`) is **out of scope** — see CS-023.
  - Payroll export target aligns with the CS-011 Payroll/HCM decision.

### CS-020 — Staff Comms (SMS) + consent
- **Feature:** [F15](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Two-way SMS that drives the call-out workflow.
- **Detailed specifications:**
  - Contact preferences, SMS consent tracking, message templates, inbound SMS handling.
  - Exposed as an A2A service (card from CS-011); wired to CS-018.
  - Respect consent: no messaging without recorded opt-in.

### CS-023 — Event data ingest pipeline
- **Feature:** [F27](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Feed local events into demand so `ADJ-EVENT-LOCAL` works without manual overrides.
- **Detailed specifications:**
  - Ingest a source (Ticketmaster / Songkick / per-venue) into an effective-dated `Event_Calendar` per store.
  - Expose to forecaster (CS-014) and solver (CS-016) as a multiplier override (+25% demand, +1 staff within 0.5 mi, ±2h/+1h window).
  - Calibrate the +25% / +1 staff values against observed uplift (reuse CS-008 back-test window).

### CS-024 — Rule-change rollout & reload flow
- **Feature:** [F28](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Make effective dating behaviour, not just a column.
- **Detailed specifications:**
  - Versioned reload endpoint the solver calls per shift generation.
  - Diff log in `Rule_Eval_Log` (`agent = "labor-compliance-agent/reload"`).
  - n8n trigger watching `coffee_shop_labor_rules.xlsx` for changes, notifying the agent.
  - Verify an `effective_from = 2027-01-01` row takes effect without redeploy.

---

## P3 — Hardening & later phases

### CS-025 — Square Sandbox replay
- **Feature:** [F17](./FEATURES.md) · **Priority:** P3 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Simulate a live POS feed for demos and integration tests.
- **Detailed specifications:**
  - Replay historical sales through Square Sandbox.
  - Drive the nightly POS sync (CS-019) from the sandbox feed.

### CS-026 — Observability across A2A
- **Feature:** [F18](./FEATURES.md) · **Priority:** P3 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Debuggable, trustworthy inter-agent calls + auditable rule reloads.
- **Detailed specifications:**
  - One trace ID propagated across all A2A calls.
  - Authentication and timeouts on each boundary.
  - Basic tracing/metrics; incorporate the CS-024 reload watch flow.

### CS-027 — Prep / Waste agent (design-only)
- **Feature:** [F20](./FEATURES.md) · **Priority:** P3 · **Size:** L (later)
- **Status:** Design-only (Phase 2)
- **Developer:** Unassigned · **Started:** — · **Duration:** TBD (design now, build Phase 2)
- **Description:** Agent Card + schema designed now, populated later; forecast-driven prep/waste reduction.
- **Detailed specifications:**
  - Draft Agent Card and data schema only.
  - No runtime build this phase; interface must be stable enough that Phase 2 starts without redesign.

### CS-028 — Inventory agent (design-only)
- **Feature:** [F21](./FEATURES.md) · **Priority:** P3 · **Size:** L (later)
- **Status:** Design-only (Phase 2)
- **Developer:** Unassigned · **Started:** — · **Duration:** TBD (design now, build Phase 2)
- **Description:** Agent Card + schema for demand-aware inventory.
- **Detailed specifications:**
  - Draft Agent Card and schema only; lock the interface for Phase 2.

### CS-029 — Loyalty agent (design-only)
- **Feature:** [F22](./FEATURES.md) · **Priority:** P3 · **Size:** L (later)
- **Status:** Design-only (Phase 3)
- **Developer:** Unassigned · **Started:** — · **Duration:** TBD (design now, build Phase 3)
- **Description:** Forecast-aware Loyalty agent; identity/consent schema designed early so later build is additive.
- **Detailed specifications:**
  - Draft Agent Card and identity/consent schema only.
  - Consent model must be defined up front (PII boundary).

---

## P0 — Data-platform blockers

### CS-042 — PostgreSQL platform decision & canonical-store migration
- **Feature:** [F42](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done — requirements pinned, `.env.example` added, `docs/data-platform.md` documents the roles decision, and `load_snapshot` proves canonical DB reads.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Make PostgreSQL the canonical store and demote Excel to fixtures and exports.
- **Detailed specifications:**
  - Pin the Postgres version; document the `.env.example` connection convention and the read-only, read-write, and manager roles.
  - Select Alembic as the migration tool and document the workbook-to-table transition, resolving the CS-006/F23 canonical-path decision.
  - Demonstrate one agent reading the canonical database rather than an `.xlsx` file.

### CS-043 — Postgres provisioning, migrations & recovery runbook
- **Feature:** [F43](./FEATURES.md) · **Priority:** P0 · **Size:** S
- **Status:** ✅ Done (2026-11-13) — Codex dev / Claude validate+document. Compose adds PgBouncer (6432, transaction pooling); migration `0001` round-trips (`test_migrations_roundtrip.py`, `spec: F43.ac3`); `docs/postgres-backup.md` backup/restore drill executed (restore + RLS spot-check = 1). Plan & validation in [docs/plans/CS-043-postgres-provisioning.md](./docs/plans/CS-043-postgres-provisioning.md). All F43 AC1–AC5 verified on the host. **Two follow-ups logged** (not blockers): (1) engine uses non-local `SET ROLE` → role leaks onto pooled backends (tenant isolation still holds via the local GUC) — switch to `SET LOCAL ROLE`; (2) the round-trip test drops data on the target DB — give it a scratch database.
- **Developer:** Codex (dev) + Claude (validate/doc) · **Started:** 2026-11-13 · **Duration:** ~1d (est.)
- **Description:** Provide reproducible local Postgres infrastructure and a recoverable schema lifecycle.
- **Detailed specifications:**
  - Docker Compose starts Postgres 16 and PgBouncer; `alembic upgrade head` works from a fresh checkout.
  - Every migration has tested upgrade and downgrade paths.
  - Add `docs/postgres-backup.md` covering scheduled `pg_dump` and a successful restore drill.

### CS-044 — Idempotent Excel-to-Postgres ETL
- **Feature:** [F44](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-11-12) — `scripts/etl_excel_to_postgres.py` imports the workbook fixtures as an idempotent tenant-scoped snapshot, validates invariants before mutation, uses COPY staging for high-volume tables, and keeps PII opt-in.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Load all current workbook fixtures into the schema without data loss or duplicate rows.
- **Detailed specifications:**
  - Implement `scripts/etl_excel_to_postgres.py` using upserts/`ON CONFLICT`, and use `COPY` for large tables.
  - Report source/target row counts and fail on stated invariants, including missing `rule_id` or invalid transaction `store_id`.
  - A second run produces the same row counts; schedule the checked ETL in CI.

### CS-047 — Canonical data schema, ERD & migrations
- **Feature:** [F47](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-11-13) — `docs/schema.md` (ERD + PK/FK/index/partition/effective-dating decisions) and Alembic migrations `0001` (full schema, RLS, roles, partitions, exclusions) + `0002` (coverage effective-dating); round-trip-reversible, verified on the host.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Define the database contract before consumers depend on it.
- **Detailed specifications:**
  - Publish `docs/schema.md` and an ERD covering every F47 table, PK/FK, delete behaviour, index, partition and effective-dating decision.
  - Model prohibited effective-date overlap with `DATERANGE`/GiST exclusion constraints where applicable.
  - Generate and review Alembic migrations from the approved schema; cross-reference F10 and F26.

## P1 — Product surfaces, data access & ingestion

### CS-030 — Manager UI foundation
- **Feature:** [F30](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-16) — FastAPI gateway (`api/`) reusing `data_access/session.py` for RLS-scoped reads + seeded demo login → HttpOnly JWT cookie; Next.js manager shell (`coffee_shop/`) with same-origin `/api/*` rewrite, auth-gated `(manager)` group, `/login`, `/dashboard` (lists the tenant's stores). 10/10 `test_api_foundation.py` pass (auth→RLS→data, fail-closed 401s, no tenant spoof); `next build` clean. Unblocks CS-061/CS-062/CS-068b/CS-070/CS-031–035. (Live browser walkthrough is the one remaining manual check; API path + build are automated.)
- **Developer:** Codex (dev) / Claude (tests) · **Started:** 2026-11-16 · **Duration:** ~1d
- **Description:** Establish the shared manager-facing Next.js application shell and backend boundary.
- **Detailed specifications:**
  - Choose and document the Next.js-to-backend integration pattern, demo authentication boundary, and LangGraph-state binding convention.
  - Implement shared navigation and layout with an authenticated manager entry point.
  - Screen stories CS-031–CS-035 consume this shared shell rather than creating independent patterns.

### CS-031 — Weekly schedule view
- **Feature:** [F31](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-27) — read-only weekly roster in the manager app (tenant-tz grid, station coverage, meal-break indicators, store/role/status + multi-week filters, shift→rule_eval_log panel). Foundation: migration `0026` (schedules.status CHECK draft/published/superseded), `agents/scheduler/persist.py` (solver output → schedules/shifts/shift_assignments + per-assignment rule_eval_log), demo seed. Gateway `/schedule` + `/schedule/shift/{id}/rules` (app_ro RLS). F31.ac1–ac7. Codex dev / Claude validate. Tests: `test_cs031_schedule_api.py` (6), `schedule-grid.test.mts` (4), migration round-trip + regressions green in CI.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Deliver the read-only, rule-explainable weekly schedule grid.
- **Detailed specifications:**
  - Support store, role, status and multi-week navigation filters; render assignments, station coverage and meal breaks.
  - Selecting a shift surfaces its `Rule_Eval_Log` references and reasons.
  - Route edits to the solver or call-out flow; no direct grid mutation.

### CS-034 — Rules admin
- **Feature:** [F34](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-14) — `compliance/rules_admin.py` + `test/test_rules_admin.py` (18 tests pass via discovery); F34 AC1–AC8 implemented; migration `0002` (coverage effective-dating) in place; BUG-014–018 fixed. **Known caveat:** `test_rules_admin.py` lacks a `unittest.main()` block so it silently runs 0 tests when invoked as a script — tracked separately (file as BUG-019).
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Provide guarded maintenance of labor rules and consent waivers.
- **Detailed specifications:**
  - Block submissions that violate F26 reconciliation, use unverified law, or conflict in effective dates.
  - Show waiver expiry warnings, including WV-0001, and route accepted edits through CS-024 with an audit record.
  - Prove the UI cannot silently save an invalid rule.

### CS-045 — Typed agent data-access layer
- **Feature:** [F45](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-14) — Claude dev / Codex tests. `coffee-scheduler/data_access/` (psycopg3 typed repository: session.py, tables.py, repository.py) + migration `0003` (RLS-protected `langgraph_checkpoints`). Parameterised, composite-PK-aware, RLS-trusting, append-only-enforcing, pooling-safe session (`SET LOCAL ROLE` + transaction-local tenant GUC). 7 integration tests (F45.ac1–ac7) pass; fixtures intact. SDD: docs/sdd-cs045.md.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Give agents a pooled, role-aware repository API instead of raw SQL.
- **Detailed specifications:**
  - Implement typed models and parameterised repository reads/writes for every F47 table.
  - Enforce the documented roles and store LangGraph checkpoints in Postgres.
  - Integration-test the layer against a test database; prohibit string-built SQL in agent code.

### CS-048 — Scheduled weather ingestion
- **Feature:** [F48](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ⏳ In progress (2026-12-04) — builder refactor **landed**: `data/build_weather_forecast.py` is now importable + idempotent with `build()`/`check_completeness()` (fail-closed on any missing 06:00–22:00 store-hour, all-null counts as missing), atomic temp-write + rename, and shared-SDK telemetry (`weather-ingest`: span `weather.ingest`, counter `weather.rows_upserted`, histogram `weather.missing_hours`, `shutdown()` in `finally`). `n8n/weather_ingest.json` + README committed. **[[BUG-099]] now fixed** (2026-12-05): the `--weather-only` incremental ETL path the workflow calls exists, upserts without pruning prior weeks, and is covered by DB-gated no-prior-week-loss / idempotent-rerun tests — so the weekly job is **unblocked**. Remaining to mark CS-048 Done: activate + verify the n8n schedule in a running environment (deploy step). Offline suite: 15 tests green (1 DB-gated skip); CS-001 validator still green.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Turn the existing weather builder into an idempotent, observable data job.
- **Detailed specifications:**
  - Schedule weekly n8n execution; upsert hourly/daily weather on location/date/hour keys.
  - Emit OTel/Loki telemetry and fail loudly when any store has missing hours.
  - Preserve Open-Meteo attribution and validate reruns do not duplicate data.

### CS-032 — Call-out approval screen
- **Feature:** [F32](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Implement the manager’s human-in-the-loop call-out approval surface.
- **Detailed specifications:**
  - Show the affected shift, ranked candidate, eligibility reasons and hard-stop legal branches inline.
  - Approve or redirect the LangGraph workflow, then send accepted results to payroll/HCM and compliance logging.
  - Preserve two-way state binding so a refresh cannot lose the approval state.

### CS-033 — Forecast review screen
- **Feature:** [F33](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Make forecast quality reviewable by managers without changing calibration directly.
- **Detailed specifications:**
  - Plot P70 versus actuals by store, day, hour and category with a selectable back-test range.
  - Provide per-hour detail including the F1 weather join and a handoff to F5 calibration.
  - Keep the screen read-only and conform to the F8 forecast contract.

### CS-035 — Calibration and rule-evaluation log viewer
- **Feature:** [F35](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Expose audit logs as searchable, exportable read-only data.
- **Detailed specifications:**
  - Filter calibration and rule-evaluation records by date, rule, employee, store and result.
  - Export the displayed results to CSV without creating a second write path.

### CS-036 — OpenTelemetry observability foundation
- **Feature:** [F36](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** ✅ Done — shared SDK bootstrap, deterministic global-provider policy, and two-service Collector-verified demo; F36 AC1–AC17 verified (2026-11-16).
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Define the shared OTel contract and demo deployment shape.
- **Detailed specifications:**
  - Pin SDK versions; document W3C propagation, metric vocabulary, sampling policy and resource attributes.
  - Provide a Compose topology for Collector, Tempo, Mimir, Loki and Grafana.
  - Demonstrate one cross-agent trace visible with a single `trace_id`.

### CS-037 — Per-agent OTel instrumentation
- **Feature:** [F37](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Instrument every runtime boundary and document emitted telemetry.
- **Detailed specifications:**
  - Trace A2A client/server calls, tools, graph transitions, solving, rule evaluation and SMS operations.
  - Emit the specified solver, rule-eval and forecast metrics; propagate `traceparent` at every A2A boundary.
  - List the emitted spans in each relevant agent `AGENTS.md`.

### CS-038 — OTel Collector deployment
- **Feature:** [F38](./FEATURES.md) · **Priority:** P2 · **Size:** S · **Plan:** [docs/plans/CS-038-otel-collector.md](./docs/plans/CS-038-otel-collector.md)
- **Status:** ✅ Done — `otel/collector-config.yaml` + root `docker-compose.observability.yml`; pinned `otel/opentelemetry-collector-contrib:0.164.0`; 12/12 spec tests pass (static + Docker validate + isolated OTLP error-trace retention); F38 AC1–AC11 verified (2026-11-15).
- **Developer:** Claude · **Started:** 2026-11-15 · **Duration:** ~1d
- **Description:** Version and run the shared telemetry Collector.
- **Detailed specifications:**
  - Add `otel/collector-config.yaml` with OTLP receivers, batching, resource attributes and tail sampling.
  - Export traces, metrics and logs to Tempo, Mimir and Loki; verify error traces are retained.

### CS-039 — LGTM backend deployment
- **Feature:** [F39](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Run the local trace, metric and log backends with a documented production route.
- **Detailed specifications:**
  - Compose starts Tempo, Mimir, Loki and their local storage dependencies from one command.
  - Verify each backend receives Collector data; document S3/Kubernetes or managed production equivalents.

### CS-040 — Provisioned Grafana dashboards
- **Feature:** [F40](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Deliver the operational dashboards called for by F40.
- **Detailed specifications:**
  - Provision all three data sources and dashboards for A2A RED, solver, rule evaluation, call-out states and trace drill-down.
  - Validate that a pasted `trace_id` correlates its spans, metrics and logs.

### CS-041 — CI observability gate
- **Feature:** [F41](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Done (2026-11-28) — F41.ac1–ac7. Per-test in-memory span-exporter harness (isolated `TracerProvider`+`InMemorySpanExporter`, no global provider mutation); exporter-backed boundary tests for HTTP/A2A/DB/tool asserting the exact span name/kind/parent (not a global non-empty list) + error-status visibility + safe attributes (no creds/PII/SQL/URLs/high-cardinality); a fail-closed **AST** changed-call-site gate (`scripts/ci/check_observability.py` + `observability_boundaries.json` registry with owner/reason exemptions) that rejects a new raw external call outside a registered adapter — proven by an uninstrumented-fixture self-test that FAILS and a registered one that PASSES; dedicated network-isolated `observability-contract` CI job in `ci.yml`. Telemetry failure never becomes business failure. Codex dev / independent Claude review (clean) / Claude test. Tests: `test_cs041_observability.py` (13), checker PASS. Verified green in a clean pinned venv.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Prevent uninstrumented external execution paths from merging.
- **Detailed specifications:**
  - Add a test-mode span exporter and CI assertion for HTTP, A2A, database and tool call paths.
  - Demonstrate that a new uninstrumented wrapper fails CI and an instrumented one passes.

### CS-046 — Read-only Excel export from Postgres
- **Feature:** [F46](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Retain an Excel view while keeping Postgres authoritative.
- **Detailed specifications:**
  - Generate the three existing workbook shapes from canonical tables using the F29 taxonomy.
  - Verify row equivalence with database content and ensure the exporter never writes back.

### CS-049 — POS data ingestion
- **Feature:** [F49](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Ingest initial and nightly POS transactions into Postgres.
- **Detailed specifications:**
  - Support Square Sandbox and a production adapter; map products through F29 and backfill before incremental sync.
  - Emit batch telemetry and route unmapped products to a visible dead-letter queue.

### CS-050 — Event-feed ingestion
- **Feature:** [F50](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Implement CS-023's event pipeline on the canonical data platform.
- **Detailed specifications:**
  - Ingest effective-dated events keyed by store, event and start time; cancellations close rows rather than delete them.
  - Publish an `event_calendar` view for the forecaster and solver, using the shared n8n/OTel pattern.

### CS-051 — Rule-change ingestion and reload notification
- **Feature:** [F51](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Implement CS-024's reload workflow for Postgres rule changes.
- **Detailed specifications:**
  - Watch inserts, updates and effective-date changes; coalesce a batch into one idempotent notification.
  - Log the reload and OTel event, then prove a running solver adopts a new effective rule within minutes.

## P2 — Analytics stories

### CS-052 — Store-manager analytics foundation
- **Feature:** [F52](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Establish the store-scoped analytics shell, RBAC and shared filters.
- **Detailed specifications:**
  - Enforce one-store manager visibility using the F45 read-only role.
  - Implement the KPI/insight/drill-down layout, fixed store selector and shared date range.

### CS-053 — Store-manager KPI dashboard
- **Feature:** [F53](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Surface daily store health as actionable KPI cards.
- **Detailed specifications:**
  - Render all F53 measures with deltas and drill-down links.
  - Every off-target card exposes the relevant rule or constraint identifier.

### CS-054 — Store-manager operational insights
- **Feature:** [F54](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Deliver manager-facing operational diagnostics.
- **Detailed specifications:**
  - Provide the F54 hourly heatmap, coverage, productivity, throughput, call-out and minor-utilisation views.
  - Drill from each compliance signal to the filtered `Rule_Eval_Log` and its cited rule.

### CS-056 — C-Suite analytics foundation
- **Feature:** [F56](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Establish company-wide analytics with drill-through to store context.
- **Detailed specifications:**
  - Enforce C-Suite all-store access and preserve audit context when drilling into CS-052.
  - Implement executive layout, cross-store comparison conventions and PDF/CSV export contract.

### CS-057 — C-Suite KPI dashboard
- **Feature:** [F57](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** Present company performance and compliance posture on one screen.
- **Detailed specifications:**
  - Render all F57 cards, top movers and drill-throughs with one-line off-target reasons.
  - Support persistent narrative annotations on anomalies.

### CS-058 — Cross-store rollup and manager drill-through
- **Feature:** [F58](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Compare store performance and preserve context while drilling in.
- **Detailed specifications:**
  - Provide the F58 matrix, sparklines, compliance/call-out/solver rollups and two-store comparison.
  - Clicking a store opens its CS-052 history with the originating executive context recorded.

## P3 — Advanced analytics

### CS-055 — Store-manager deep analytics
- **Feature:** [F55](./FEATURES.md) · **Priority:** P3 · **Size:** M
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Provide pre-built forensic views for a single store.
- **Detailed specifications:**
  - Implement the F55 elasticity, product-mix, solver, labour-law, ESSTA, FPC and override analyses.
  - Source heavy aggregates from the F47 materialised views and document each metric definition.

### CS-059 — C-Suite deep analytics
- **Feature:** [F59](./FEATURES.md) · **Priority:** P3 · **Size:** L
- **Status:** Not started
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est.)
- **Description:** Provide strategic cross-store analytics without ad-hoc SQL.
- **Detailed specifications:**
  - Implement every F59 cohort, elasticity, forecast-quality, ROI, compliance and coverage analysis.
  - Define refresh cadence and validation for each materialised aggregate.

---

## Phase 1 — SaaS multi-tenancy (CS-060 … CS-070)

Stories for features **F60–F70** (see [`FEATURES.md`](./FEATURES.md) and the plan docs
[`../PLAN.md`](../PLAN.md) / [`docs/architecture/saas-multi-tenancy.md`](./docs/architecture/saas-multi-tenancy.md)).
Convert the single-tenant deployment to a shared-schema multi-tenant SaaS; Maven Roasters becomes the
`maven-demo` seed tenant. Sequenced in three waves: **Wave 1 (P0 foundation)** CS-060 → CS-061 → CS-068 →
CS-070 → CS-062; **Wave 2 (P1 SaaS surface)** CS-063/CS-067/CS-066/CS-064/CS-065; **Wave 3 (P2)** CS-069.
CS-068 is a **gate** — no second tenant is provisioned until its suite is green. These depend on the
Postgres data plane (F42–F47); until that lands they are **Blocked**.

### CS-060 — Tenancy model & Row-Level Security (umbrella)
- **Feature:** [F60](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ◑ Core landed via migration `0001` (shipped under CS-047); **unblocked** (the F42–F47 data plane is Done — CS-042/043/044/047). `0001` already provides the `tenants` table, `tenant_id` + `ENABLE`/`FORCE` RLS + `NULLIF` `tenant_isolation` policy (USING + WITH CHECK) on domain tables, the non-owner `app_rw`/`app_ro`/`secrets_rw` roles, the `maven-demo` seed, and the pooling-safe `SET LOCAL` session pattern. **Remaining = hardening**, tracked by BUG-020 (tenants-root RLS), BUG-021 (default-partition RLS), BUG-022 (fail-closed cast), BUG-024 (online-migration gotchas), BUG-025 (session guards) + a reusable session-context middleware (ties F45/CS-045). BUG-023's global-table carve-out is fixed. F60 ACs tightened 2026-11-14.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~5d (est., sum of sub-stories)
- **Description:** The foundation: `tenant_id` on every domain table, Postgres RLS as the isolation guarantee, and the session plumbing that sets tenant context per request. Broken into three sub-stories.

#### CS-060a — Schema, `tenant_id` & scale-safe migration
- **Feature:** [F60](./FEATURES.md) · **Priority:** P0 · **Size:** M · **Status:** ✅ Done via migration `0001` — schema built tenant-aware from inception (`tenant_id NOT NULL` + composite `(tenant_id, …)` indexes on every tenant-owned domain table; `maven-demo` seed; ETL takes `--tenant-slug`). Greenfield, so the scale-safe backfill / `CONCURRENTLY` / `NOT VALID`→`VALIDATE` procedure was not needed — it applies to any **future** online column add (BUG-024). Global reference-table carve-out refined by BUG-023.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - Add `tenants` root table; add `tenant_id UUID NOT NULL REFERENCES tenants(id)` to every F47 domain table; recreate every index / global `UNIQUE` with a leading `tenant_id` (F60.AC1).
  - Migration is **scale-safe**: batched backfill, `CREATE INDEX CONCURRENTLY`, `NOT NULL` via `ADD CONSTRAINT … NOT VALID` → `VALIDATE` (PLAN §7, §15.6); snapshot before cutover.
  - Backfill all existing rows to the `maven-demo` tenant; ETL (F44) gains a `tenant_id` arg.
- **Cross-refs:** F47, F44.

#### CS-060b — RLS policies + non-owner `app_rw` role
- **Feature:** [F60](./FEATURES.md) · **Priority:** P0 · **Size:** S · **Status:** ✅ Done via migration `0001` — `ENABLE` + `FORCE` RLS + `tenant_isolation` (NULLIF form, USING + WITH CHECK) on domain tables; app connects as non-owner `app_rw` (no `BYPASSRLS`). RLS functionally verified (own tenant sees rows, other tenant 0, cross-tenant write rejected by WITH CHECK, no-context denies). **Hardening remaining:** BUG-020 (tenants root table unprotected), BUG-021 (default partitions lack FORCE).
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Detailed specifications:**
  - `ENABLE` **and** `FORCE ROW LEVEL SECURITY` on every domain table; `tenant_isolation` policy with both `USING` and `WITH CHECK` on `current_setting('app.tenant_id', true)::UUID` (F60.AC2).
  - App connects as a non-owner `app_rw` role (DML only, no `BYPASSRLS`); only the migration/ETL role bypasses (F60.AC3). This is the fix for the owner-bypass fail-open.
- **Cross-refs:** architecture §2.4 + §14.1; verified by CS-068.

#### CS-060c — Per-request tenant session context
- **Feature:** [F60](./FEATURES.md) · **Priority:** P0 · **Size:** S · **Status:** ◑ Partial — the per-request contract is implemented and RLS-verified: pooling-safe `SET LOCAL ROLE app_rw` + transaction-local `set_config('app.tenant_id', …, true)` in `compliance/rules_admin.py` (and used by the compliance engine), fail-closed to zero rows with no context. PgBouncer transaction mode is configured (F43). **Remaining:** a reusable session-context middleware (ties F45/CS-045) + the BUG-025 guards (assert `not autocommit`; use `SET LOCAL ROLE` everywhere, not the engine's non-local `SET ROLE` — BUG-013).
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Detailed specifications:**
  - PgBouncer transaction mode; the ORM middleware opens a transaction, `SET LOCAL app.tenant_id` from the JWT, and asserts it is set before the first statement (F60.AC4; `SET LOCAL` needs an explicit txn).
  - A query with no tenant context returns zero rows (fail-closed).
- **Cross-refs:** architecture §2.5 + §14.1.

### CS-061 — Auth + per-tenant RBAC (umbrella)
- **Feature:** [F61](./FEATURES.md) · **Priority:** P0 · **Size:** M
- **Status:** ✅ Done (2026-11-17) — CS-061a core auth, CS-061b hardening, and CS-061c invitations/audit are all ✅ Done. (Multi-tenant membership split and real invite email are deferred follow-ups.)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~6d (est., sum of sub-stories)
- **Description:** Identity, roles, tokens, and the full auth-hardening surface. Blocks every UI route.

#### CS-061a — Core auth (users, roles, login, JWT)
- **Feature:** [F61](./FEATURES.md) · **Priority:** P0 · **Size:** M · **Status:** ✅ Done (2026-11-16) — Argon2id tenant identities, least-privileged/RLS-safe auth persistence, RS256/JWKS login, strict browser cookies, refresh rotation/reuse detection, a fail-closed gateway cutover, and manager UI one-shot refresh recovery. Independent release validation: 8 auth contracts + 3 cookie regressions + 13 gateway + 12 manager UI + 9 CS-030 + 14 live RLS checks; Next tests/lint/build pass. BUG-035–037 resolved.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - `tenant_users` (roles `owner`/`manager`/`staff`/`read_only`, per-tenant email uniqueness) + `saas_admins` (MFA); argon2id hashing (F61.AC1).
  - Login issues an **asymmetrically-signed** JWT (RS256/ES256; reject `alg=none`; validate `iss`/`aud`/`exp`) with tenant/user/role claims; short access token + rotating refresh with reuse detection (F61.AC2).
- **Cross-refs:** PLAN §3; architecture §3.

#### CS-061b — Auth hardening
- **Feature:** [F61](./FEATURES.md) · **Priority:** P0 · **Size:** S · **Status:** ✅ Done (2026-11-16) — per-request canonical principal/tenant revocation, durable reset and session invalidation, tenant-account plus client-IP throttles, AES-256-GCM TOTP/recovery state, narrow `auth_svc` functions, and a reversible 0011 migration. Independent validation: 108 in-scope checks, live PostgreSQL pooled-path proof, and adversarial probes all green. BUG-038–040 resolved.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1.5d (est.)
- **Detailed specifications:**
  - Per-request revocation: middleware re-checks tenant `status` + user `is_active`, backed by a revocation list, so suspension takes effect within one access-token TTL (F61.AC3).
  - Password reset (time-boxed single-use token), login rate-limiting / lockout, optional TOTP MFA for `owner`/`manager` (F61.AC4).
- **Cross-refs:** PLAN §15.2; architecture §14.2.

#### CS-061c — Invitations, membership & audit log
- **Feature:** [F61](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** ✅ Done (2026-11-17) — migration `0012` adds `tenant_invitations` + append-only `audit_log` (RLS ENABLE, `app_rw` INSERT+SELECT only — no UPDATE/DELETE — plus six `auth_*` SECURITY DEFINER functions granted to `auth_svc`, reversible downgrade); repository seam (ABC + in-memory/database/pooled) + service invite/accept/list/revoke with role-escalation RBAC, digest-only tokens, TTL, audit weaving, and a `LogInvitationNotifier` stub; `POST/GET/DELETE /invitations` + public rate-limited `POST /invitations/accept`; isolation gate extended (audit_log append-only assertion + both new tenant tables). Verified: `test_f61*` 59/59, `test_api_foundation` 9/9, `test_isolation_gate` 14/14, `alembic downgrade 0011`→`upgrade head` clean. Review filed BUG-041..044 (duplicate-invite 500, audit-outage login 500, per-process accept throttle, list ordering). Multi-tenant membership split (`users`/`tenant_memberships`) and real invite email deferred.
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - `tenant_invitations` + invite→email→accept flow to add members (F61.AC5); consider separating identity (`users`) from `tenant_memberships` so one person joins many tenants.
  - **Append-only** `audit_log` (`app_rw` has INSERT only) covering auth events, admin actions, and impersonation (records `impersonated_by` + target).
- **Cross-refs:** PLAN §15.3–15.4; architecture §14.3–14.4.

### CS-062 — Tenant onboarding
- **Feature:** [F62](./FEATURES.md) · **Priority:** P0 · **Size:** M · **Status:** ✅ Done (2026-11-19) — migration `0016`: atomic signup (tenant+owner, reserved-slug denylist reused from CS-070, duplicate→409 mapping both `UniqueViolation` and `P0001`), token-stub email verification + `require_email_verified` gate, 14-day trial (`onboarding_signup`), nightly `onboarding_suspend_expired_trials`, idempotent jurisdiction-gated `onboarding_provision` (refuses an unverified jurisdiction, never NY-defaults), and the **trial-status fix** (`auth_access_state` widened to `active+trial`). Verified 9/9 CS-062 + existing suites green. **Independent review (Claude):** found + fixed BUG-058 (template seed was ETL-order-dependent → empty on a clean deploy) with `scripts/seed_rule_templates.py` + documented bootstrap order; excluded Codex's unrequested CI scope-creep (`.github/`, `ruff.toml`, `scripts/ci/`, a `pytest` requirement that violates the no-pytest rule).
- **Developer:** Codex (dev+tests) / Claude (review) · **Started:** 2026-11-19 · **Duration:** ~3d (actual)
- **Detailed specifications:**
  - Signup creates tenant + owner in one transaction; slug format + **reserved-slug denylist** validated; duplicate → 409 (F62.AC1).
  - Email verification gates solver use; 14-day trial + nightly suspension job (F62.AC2–AC3).
  - Delivered backend signup/verify/trial/provision flow in migration `0016`, API routes, auth_svc-only
    SECURITY DEFINER ports, an idempotent suspension script, and verified NY templates. The first-run wizard,
    real email, full F19 library, billing exemption, solver, and `tenant_secrets` remain deliberately deferred.
- **Cross-refs:** F10/F19 (jurisdiction rule templates); architecture §4 + §14.13.

### CS-063 — Per-tenant configuration
- **Feature:** [F63](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked (on CS-060, CS-061)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - Structured per-tenant config (jurisdiction, per-store hours, coverage rules, cost targets, demand adjustments) in RLS-protected tables; non-secret flags in `tenants.settings` JSONB (F63.AC1).
  - Per-tenant **credentials** in an encrypted `tenant_secrets` table — never plaintext JSONB (F63.AC2); a `SELECT *` / admin UI never exposes a secret.
- **Cross-refs:** architecture §5 + §14.1; PLAN §4.

### CS-064 — SaaS admin surface (umbrella)
- **Feature:** [F64](./FEATURES.md) · **Priority:** P1 · **Size:** L · **Status:** Blocked (on CS-061, CS-070)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est., sum of sub-stories)
- **Description:** Separate admin app/auth/deploy for tenant operations. Broken into read UI + actions.

#### CS-064a — Tenant list, detail & usage
- **Feature:** [F64](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:** tenant list (search/filter/paginate), tenant detail (usage, last login, plan, payment status), aggregate dashboard (MRR, active tenants, totals); separate app/auth/deploy, tenant users cannot reach `/admin` (F64.AC1, AC4).

#### CS-064b — Admin actions (suspend / impersonate / plan)
- **Feature:** [F64](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:** suspend/activate/churn (append-only audit); capped-duration impersonation recording `impersonated_by`; plan management via Stripe (F64.AC2–AC3). Depends on CS-061c audit log.

### CS-110 — Customer-support cross-tenant access (umbrella)
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** L · **Status:** Blocked (on CS-061, CS-064)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~10d (est., sum of sub-stories)
- **Description:** The support **super-user** flow (F81): a `saas_admins` agent signs in and enters any
  tenant to reproduce/validate/resolve user-reported issues — time-boxed, read-first, reason-tagged and
  fully audited, with RLS containment to one tenant. Specifies the impersonation flow F64/CS-064b
  deferred. Broken into identity, directory, session, audit/writes and containment hardening.

#### CS-110a — Super-user identity & MFA login
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-061b)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Detailed specifications:** `saas_admins` authentication (argon2id + **required** MFA), separate from
  tenant login; issue an `is_saas_admin=true` token carrying **no** `tenant_id` until a tenant is entered;
  a tenant user can never obtain `is_saas_admin`, and a super-user never lands in a tenant view
  implicitly; MFA-disabled super-user cannot sign in (F81.AC1).

#### CS-110b — Tenant directory & search
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-110a)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Detailed specifications:** list/search **every** tenant by name/slug/owner-email (paginated), exposing
  only directory metadata (name, slug, status, plan, last activity) — never tenant business data — before
  a session opens; lookups rate-limited and append-only audit-logged (F81.AC2). Reuses CS-064a where it
  overlaps.

#### CS-110c — Scoped, time-boxed impersonation session
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-110a, CS-061c)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:** entering a tenant issues a **capped-duration**, single-`tenant_id`,
  **read-only** support token (`is_saas_admin=true`, `impersonated_by=<agent>`); open/close and the
  **reason/ticket reference** are append-only audited; auto-expire + immediate revoke, expired/revoked
  rejected; persistent impersonation **banner** + one-click **End session** returning to the support
  surface with no residual tenant context (F81.AC3, AC7).

#### CS-110d — Audited actions & write elevation
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-110c)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Detailed specifications:** every request under a session recorded in append-only `audit_log`
  (`actor_type='saas_admin'`, `impersonated_by`, target, action, before/after for writes, IP/UA);
  writes require an explicit, reason-logged **read→write elevation** (itself audited); irreversible /
  money-moving / security-setting actions **blocked or double-gated** even when elevated; the trail is
  tamper-evident and queryable per tenant and per agent (F81.AC4, AC5).

#### CS-110e — Containment & isolation-gate coverage
- **Feature:** [F81](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-110c, CS-068)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Detailed specifications:** RLS binds every read/write under a session to the single entered
  `tenant_id`; a crafted `tenant_id` cannot widen the session; support access never weakens the tenant's
  own RLS/security controls; extend the F68 isolation gate (`test/test_cs068b_http_isolation.py`) to prove
  a support session is contained to exactly one tenant, with adversarial tests (stale/revoked token,
  escalation-without-elevation, cross-tenant read/write) (F81.AC6).

### CS-065 — Billing & plan tiers (umbrella)
- **Feature:** [F65](./FEATURES.md) · **Priority:** P1 · **Size:** L · **Status:** Blocked (on CS-062)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~8d (est., sum of sub-stories)
- **Description:** Stripe integration + plan enforcement. Broken into integration + enforcement.

#### CS-065a — Stripe integration & signed webhooks
- **Feature:** [F65](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:** `Customer` + `Subscription` per tenant; three plan tiers; webhook handler with **signature verification** + idempotency/event-log, mapping events to `tenants.plan`/`status` (F65.AC1–AC2).

#### CS-065b — Plan enforcement & dunning
- **Feature:** [F65](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:** payment-failure → 7-day grace → suspend; **downgrade enforcement** when usage exceeds the new plan; proration, tax (Stripe Tax/VAT), dunning emails (F65.AC3–AC4).

### CS-066 — Usage tracking & quotas
- **Feature:** [F66](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked (on CS-060; CS-065 for billing)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - Per-tenant metered counters from real events (solver runs, forecasts, SMS, storage, API) rolled up per period (F66.AC1).
  - Quota enforcement with **429** + `Retry-After` + quota context (F66.AC2); DB-level noisy-neighbor guards (`statement_timeout`, `work_mem`, connection limits, fair-share solver queue) (F66.AC3).
- **Cross-refs:** PLAN §15.7; architecture §14.7.

### CS-067 — Tenant-scoped observability
- **Feature:** [F67](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** Blocked (on CS-060; extends F37)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - `tenant.id`/`tenant.slug` as OTel **resource attributes** (not metric labels); Grafana `tenant` variable; Loki scoped by `tenant.id`; per-tenant alerting (F67.AC1–AC2).
  - Span/log **PII-scrubbing** processor (no SSN/address/DOB, no raw SMS, no LLM payloads with PII) (F67.AC3).
- **Cross-refs:** PLAN §15.5; architecture §14.5.

### CS-068 — Multi-tenant isolation test suite (GATE)
- **Feature:** [F68](./FEATURES.md) · **Priority:** P0 (gate) · **Size:** M · **Status:** ✅ **CS-068a (DB gate)** and **CS-068b (HTTP/auth gate)** done — `test/test_isolation_gate.py` remains the DB regression gate and `test/test_cs068b_http_isolation.py` self-seeds two rollback-only tenants to prove the HTTP/auth boundary (401/403/404 discipline, JWT claim attacks, route binding, suspension, rotation/replay, cache/PII scrub, and the F68 spec-tag meta-test). The impersonation flow and `/billing` suspension exemption remain explicitly deferred. **The gate found + fixed two real gaps (Claude review confirmed):** (1) unknown-tenant login passed the slug *string* as a UUID throttle key → DB error/leak; now a deterministic `uuid5` throttle bucket → generic 401 while still throttling; (2) added `no-store`/`Vary: Host` response middleware + a tenant-scoped `GET /invitations/{id}` that 404s a foreign id (no existence disclosure).
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - Cross-tenant read/insert/update/delete per table denied under RLS; owner-connection denied (proves `FORCE`); `WITH CHECK` write rejection; 401/403/404 behaviour (F68.AC1–AC2).
  - **Pooled-connection context-bleed** test; JWT `alg=none`/tamper/expired-refresh; impersonation escalation; cache-key isolation; PII-scrubbing assertion (F68.AC3–AC4).
  - Every test `spec: F68.ac#`; wired as a CI gate before any multi-tenant deploy (F68.AC5).
- **Cross-refs:** PLAN §9 + §15.14; architecture §11 + §14.14. **No second tenant provisioned until green.**

### CS-069 — Data export / delete (GDPR)
- **Feature:** [F69](./FEATURES.md) · **Priority:** P2 · **Size:** M · **Status:** Blocked (on CS-060)
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Detailed specifications:**
  - Per-tenant export (signed, time-limited URL; completeness verified) (F69.AC1).
  - Tenant delete timeline: soft-delete (`churned`) → grace → hard delete → **backup purge**, reactivation window, audit-logged (F69.AC2); **employee-level** right-to-be-forgotten (F69.AC3); documented **per-tenant restore** path + encrypted backups (F69.AC4).
- **Cross-refs:** PLAN §15.12; architecture §14.12.

### CS-087 — Soft-delete data lifecycle
- **Feature:** [F69](./FEATURES.md) · **Priority:** P1 · **Size:** M · **Status:** ✅ Done
- **Detailed specifications:** Tier-A editable records have marker columns, restrictive live-row policies, and
  partial indexes; the repository helper and CI guard prohibit normal hard deletes. Tier-B/C classifications and
  the audited F69 erasure carve-out are documented in `docs/plans/CS-087-soft-delete-lifecycle.md`.

### Migrations 0014/0015 — audit_log hardening (reconstructed 2026-11-19)
- **Feature:** [F61](./FEATURES.md) (CS-061c follow-up) · **Priority:** P1 · **Size:** XS · **Status:** ✅ Done
- The shared data plane was at Alembic `0015` while the repo chain ended at `0013` — another session had
  applied two audit-hardening migrations whose files were never committed. Reverse-engineered from the live DB
  and reconstructed as reversible migrations so repo and DB agree: **`0014`** revokes `app_rw`'s direct
  `INSERT, SELECT` on `audit_log` (and the `audit_log_id_seq` grant) so audit rows are written **only** through
  the `auth_svc` `auth_record_audit` function; **`0015`** adds the `audit_log_append_only` `BEFORE UPDATE/DELETE`
  trigger (`audit_reject_mutation()` → `RAISE 'audit_log is append-only'`) so the table is immutable regardless
  of grants. `test_isolation_gate` updated (audit_log is now function-write-only like the other auth tables);
  round-trip `0013↔0015` verified; all suites green.

### CS-070 — Tenant routing
- **Feature:** [F70](./FEATURES.md) · **Priority:** P0 · **Size:** S · **Status:** ✅ Done (2026-11-19) — strict edge resolver (`api/routing.py`), `resolve_active_slug` (active+trial routable; suspended/churned/unknown → uniform 404), reserved-slug denylist, trusted-proxy client-IP boundary (fixes BUG-045), principal↔route 403 binding before RLS, origin-CSRF for cookie-authed unsafe methods, and safe 308 canonical redirects. 16 CS-070 tests + BUG-045 regression green; f61 65, isolation_gate 14, api_foundation 9, next build+lint clean. **Independent review (Claude):** applied an opt-in gate (`TENANT_ROUTING_ENABLED`) so the default single-tenant demo keeps working (BUG-056); filed BUG-056/BUG-057. Wildcard TLS/CORS-engine/cache-partitioning/CS-068b/CS-062 deferred per plan.
- **Developer:** Codex (dev+tests) / Claude (review) · **Started:** 2026-11-19 · **Duration:** ~1d
- **Detailed specifications:**
  - `api/routing.py` resolves an immutable route context from strict production subdomains or development `/t/<slug>/`, before handler/RLS work; unknown/suspended/churned/lookup failure share one cache-safe 404 (F70.AC1).
  - Shared **reserved-slug denylist**, trusted-proxy forwarding/client-IP boundary, principal↔route binding, exact-origin cookie CSRF check, and safe canonical 308 aliases are covered by `test_cs070_routing.py` / `test_cs070_client_ip.py` (F70.AC2/AC3).
  - Wildcard TLS issuance, HTTP→HTTPS edge redirect, certificate monitoring, full CORS allow-list/cache partitioning, CS-068b attack matrix, and CS-062 signup validation remain deliberately deferred per the locked CS-070 plan.
- **Cross-refs:** PLAN §15.10; architecture §14.10.

---

## Phase 2 — Employee experience & workforce actuals (CS-071 … CS-086)

Closes the employee side of the loop (F71–F77) and the actuals/payroll/MLOps loops (F78–F80). All of these
depend on the Postgres data plane (F42–F47) and multi-tenancy (F60–F70) being in place; several are hard
prerequisites for others (F73 actuals feed F78 payroll and F80 MLOps; F72 availability feeds F11 and F76).

### CS-071 — Employee app shell + `employee` role & self-scoped RLS
- **Feature:** [F71](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-29) — Migration `0027` links `tenant_users.employee_id` to the roster and adds the `app_employee` role, `app.employee_id` GUC, fail-closed `app_current_employee()`, `employee_self_scope` RLS, and `employee_published_schedule()` as a `SECURITY DEFINER` function. The gateway adds `Principal.employee_id` and `require_employee()`, and the `(employee)` UI group adds the staff shell. Verified with real Postgres at `0027` and offline gateway checks (employee RLS 6/6, gateway 14/14, migration round-trip 7/7, seeded CS-068 isolation 14/14, CS-068b HTTP isolation 11/11, BUG-031 3/3).
- **Description:** Stand up the employee-facing surface and its authorization boundary.
- **Detailed specifications:**
  - Add an `employee` RBAC role (F61) distinct from `manager`; the app authenticates and resolves the signed-in `employee_id`.
  - RLS/service scope: an employee reads only their own rows (shifts, punches, availability, requests, credentials) plus open shifts at eligible locations; cross-employee/cross-tenant access returns 404.
  - Mobile-first shell with the manager-UI integration pattern (F30) reused; no write path to `labor_rules`, schedules, or other employees.
  - Depends on F61 (auth), F60 (RLS). Prove isolation with a test that one employee cannot read another's data.

### CS-072 — My-schedule view (published-only, offline-cached)
- **Feature:** [F71](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-29) — `GET /me/schedule` returns only the signed-in employee’s published shifts through the locked `employee_published_schedule()` definer, and the `(employee)/me/schedule` weekly grid uses a thin `localStorage` offline cache. Verified on PostgreSQL at `0029` with the my-schedule suite (including BUG-078), gateway 11/11, migration round-trip, CS-071 RLS, CS-073 availability, and CS-068 isolation 14/14. BUG-031 passed 3/3 with `api.db` unloaded on `api.app` import, and the BUG-019 guard passed.
- **Description:** The employee sees their published schedule.
- **Detailed specifications:**
  - Render only **published** schedule versions (F74); drafts are never visible to staff.
  - Last-fetched schedule is cached and shown with a "last updated" stamp when offline.
  - Times rendered in the tenant/store timezone; a shift crossing midnight is shown on the correct business day.

### CS-073 — Availability model & intake
- **Feature:** [F72](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-29) — Migration `0028` adds effective-dated `employee_availability` with GiST overlap exclusion and `app_employee` self-scoped RLS. The solver adds the `availability` assumption group and keeps the persona fallback, preserving the objective of 38300. Employees manage their weekly windows through `GET /me/availability`, `PUT /me/availability`, and the `(employee)/availability` UI. Verified against real PostgreSQL at `0028` (availability 5/5, solver 10/10, gateway 19/19, migration round-trip 7/7, CS-016b DB 12/12, CS-016c DB 9/9, CS-068 isolation 14/14, CS-068b HTTP isolation 11/11, and CS-071 suites passing).
- **Description:** Replace the static `availability_persona` with real, effective-dated availability.
- **Detailed specifications:**
  - New `employee_availability` table: recurring weekly pattern + dated exceptions as time windows, `DATERANGE` effective-dating, RLS by employee; GiST exclusion rejects overlapping/contradictory rows at write.
  - The solver (F11) reads the window **in force for the shift date** (tenant-local, as-of discipline per F10), as a hard unavailable constraint; scheduling outside it requires a logged manager override.
  - Minor availability interacts with F10 school-day limits — the stricter of availability and legality wins.

### CS-074 — Time-off / PTO request & approval workflow
- **Feature:** [F72](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-29) · **Developer:** Claude (dev + verify + QA; Codex was rate-limited) · **Duration:** ~3d (est.)
- **Outcome:** Migration `0032` adds `time_off_requests` with a requested→approved/denied/cancelled state machine, a GiST exclusion barring overlapping live (requested/approved) requests per employee, self-scoped `app_employee` RLS (file/list/cancel own) with the approve/deny transition reserved to `app_rw`, and a `record_time_off_decision()` definer for the audit trail. The solver loads approved leave (`TimeOffPeriod`) and makes a covered day a hard exclusion in a dedicated `time_off` assumption group (`diagnose_infeasibility` names it); an employee with no approved leave is unchanged (CS-092 objective 38300 preserved). Employee `POST/GET/cancel /me/time-off` and manager `GET /time-off` + approve/deny; approving over an already-published shift returns the conflicting shifts so the manager re-publishes — the shift is never dropped. Minimal employee request form + manager approval queue UI. Verified on a real `0032` Postgres: F72.ac9–ac13 (specified in `docs/sdd-cs074.md`), CS-068 isolation gate 14/14, CS-016/CS-092/CS-094 solver regression, bug031 + BUG-019 + CS-041 boundary check green. Branch `jbaker7989/cs074-077-078-schedule-lifecycle` (`1bf453e`). Plan: [schedule-lifecycle plan](./docs/plans/CS-078-077-074-BUG079-schedule-lifecycle.md). QA follow-up: [[BUG-080]].
- **Description:** Employees request leave; managers approve; the solver honors it.
- **Detailed specifications:**
  - New `time_off_requests` with a requested → approved/denied state machine and an auditable approval trail (who/when).
  - Approval before generation removes the employee from that day (hard constraint); a request touching an already-published shift surfaces the conflict and routes through F74 re-publish rather than silently dropping the shift.
  - Overlap with an existing approved request is rejected, not double-counted.

### CS-075 — Time & attendance capture (punches, actual-vs-scheduled)
- **Feature:** [F73](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-30)
- **Outcome:** Migration `0034` adds `time_entries` with idempotent raw punches and audited, immutable `corrected_from` corrections. A DST-correct, half-open calculator reports actual hours and scheduled variance. Employees use `POST /me/punch` and `GET /me/timesheet` through the clock and timesheet UI, and managers use `GET /attendance` and `POST /attendance/{shift}/correct` through the variance board. Verified [F73.ac5–ac9](./docs/sdd-cs075.md) with PostgreSQL at `0034`, offline midnight and DST tests, gateway 11/11, migration round-trip, and CS-068 isolation 14/14. Observability, traceability, BUG-031, BUG-019, and CS-092 also passed.
- **Description:** Capture what actually happened — the missing actuals source of truth.
- **Detailed specifications:**
  - New `time_entries` (clock in/out + break punches) tied to `shift_id`, RLS by tenant/employee; duplicate punches idempotent.
  - Actual hours computed **half-open and DST-correct** reusing the F10 time helpers (never naive wall-clock); a midnight-crossing shift attributes hours to the correct business day; unscheduled punches are captured and flagged, not dropped.
  - Actual-vs-scheduled variance queryable per employee/day/store; a missed/edited punch needs an audited manager correction that never overwrites the raw punch.

### CS-076 — No-show detection → F14 cover trigger
- **Feature:** [F73](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-30)
- **Outcome:** Migration `0035` adds `shift_cover_requests` with a partial unique index for idempotent emission per shift assignment. The `evaluate(now, grace)` detector flags no-shows and resolves open requests on late clock-in. Managers can run evaluation with `POST /attendance/evaluate-no-shows` and view requests through `GET /attendance/cover-requests` and the Attendance cover list. The spec documents the pending n8n cron wiring. PostgreSQL at `0035` passed detection, idempotency, grace and late resolution, audit, RLS, and migration round-trip [F73.ac10–ac13](./docs/sdd-cs076.md). The CS-068 isolation gate passed 14/14 and gateway tests passed 15/15, along with observability, traceability, BUG-031, BUG-019, and CS-075/CS-074 regressions.
- **Description:** Turn a missing clock-in into an automatic cover search.
- **Detailed specifications:**
  - A scheduled shift with no clock-in by a configurable grace window past start is flagged **no-show**.
  - Emits the F14 cover-workflow trigger **exactly once** (idempotent) per shift; a late clock-in after the flag resolves it with an audit note.
  - The no-show + resolution is logged for audit and feeds reliability metrics.

### CS-077 — Schedule draft edit + live F10/F26 re-validation
- **Feature:** [F74](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-29) · **Developer:** Codex (dev) / Claude (verify, QA) · **Duration:** ~4d (est.)
- **Outcome:** Migration `0031` adds `schedules.row_version` (an optimistic-concurrency etag for draft edits). DRAFT-only `POST/DELETE/PATCH /schedule/{id}/assignments` each build a `compliance.Proposal` and run the real F10 `judge` (a hard FAIL refuses inline with the `rule_id`/reason, nothing written), re-check F26 coverage (hard crew minima refuse; forecast-utilisation shortfalls warn), bump `row_version` and audit in one transaction; a quoted If-Match `row_version` gives optimistic concurrency (stale → 409, nothing saved); editing a published/superseded schedule is refused; the LLM never edits. Shared coverage logic was extracted to `agents/scheduler/coverage_policy.py` (reused by the solver and the edit path) with no solver behaviour change. Verified on a real `0031` Postgres: draft-edit F74.ac7–ac11, compliance-reuse legality, full solver regression (`cs016b/c/d`, `cs092` @ 38300, `cs094`) green, CS-068 isolation gate 14/14, migration round-trip, and the CS-041 observability boundary check. Branch `jbaker7989/cs074-077-078-schedule-lifecycle` (`8a4ff6e`). Plan: [schedule-lifecycle plan](./docs/plans/CS-078-077-074-BUG079-schedule-lifecycle.md). (Status recorded by Claude: the Codex worker stalled on a rate-limit prompt after verification.)
- **Description:** Let managers hand-edit the solver output without breaking legality.
- **Detailed specifications:**
  - A manual assignment edit is re-validated live against F10 legality and F26 coverage (reuse the F34/F10 evaluation path); an invalid edit is refused with the specific rule/constraint cited inline and the schedule is not saved invalid.
  - Edits operate on a **draft** version; the LLM may explain (F13) but never edits.
  - Optimistic concurrency: two managers editing the same week → the stale save is blocked (version/etag).

### CS-078 — Schedule publish, versioning & notify
- **Feature:** [F74](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-29) · **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Ship the approved schedule to staff and lock it.
- **Detailed specifications:**
  - Publish transitions `draft → published`, writes an immutable version, and notifies affected employees **once** (idempotent) via F15/F71.
  - Publishing a week with an unresolved **hard** violation is refused (not warned); post-publish edits create a new version with a diff.
  - Only the published version is visible to employees (CS-072); every publish/edit is audited.
- **Outcome:** Migration `0030` adds `schedules.version`, `published_at`, and `published_by`, a partial unique index enforcing one live publication per tenant, store, and week, immutable `schedule_versions` snapshots with diffs, and idempotent `schedule_notifications`. `POST /schedule/{schedule_id}/publish` refuses drafts with a cited hard violation and sends affected employees an in-app notice on success. `GET /schedule/{schedule_id}/versions` and `GET /schedule/versions/{version}` expose history and diffs, and `GET /me/notifications` and `POST /me/notifications/{id}/read` support self-scoped notices. Verified on PostgreSQL at `0030` with F74.ac1–ac6, CS-072 published-only visibility, migration round-trip, gateway 11/11, CS-068 isolation 14/14, solver and compliance regressions (CS-016b/c/d, CS-092 objective 38300, BUG-072/073), and the BUG-031 and BUG-019 guards.

### CS-079 — Open-shift post + atomic claim with legality gate
- **Feature:** [F75](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** In progress · **Developer:** Codex · **Duration:** ~3d (initial estimate)
- **Delivered in candidate:** Manager and solver-origin vacancies, signed incremental overtime and supported same-workday spread quotes, audited price refresh, atomic awards, and in-app notifications for publication and recorded claim outcomes. The expiration runner handles overdue reservations in bounded, tenant-allowlisted batches independently of new claims. The deployment scheduler still needs to invoke it. Unsupported premium policies and F15 external delivery remain open.
- **Description:** Post unfilled shifts; eligible staff claim them, legally.
- **Detailed specifications:**
  - Managers/solver post **open shifts**; a claim is allowed only if the employee passes F10 legality + coverage for that specific shift, else refused with the citing rule.
  - Claims are **atomic**: two employees claiming the same open shift → exactly one wins; the loser sees "already taken" (no double-book).
  - First-come confirms immediately; manager-approval mode holds pending; both audit + notify, and route through F74 as a published change. A claim that triggers overtime/clopening surfaces the premium (F10) before confirm.

### CS-080 — Employee-initiated shift swap
- **Feature:** [F75](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Description:** Staff swap shifts within the guardrails.
- **Detailed specifications:**
  - An employee offers a shift; an eligible peer claims it; the swap is confirmed only if F10 legality holds for **both** parties — legal for one but not the other is refused for both.
  - Confirmed swaps route through F74 (versioned) and notify; the whole exchange is audited (extends F14).

### CS-081 — Fairness objective terms + per-tenant weights
- **Feature:** [F76](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~4d (est.)
- **Description:** Make the solver fair, not just cheap and legal.
- **Detailed specifications:**
  - Add **soft** objective terms to F11: undesirable-shift equity (opens/closes/weekends), clopening-load balance, preference satisfaction (F72), hours-equity vs contracted min/max, optional seniority — never overriding a hard F10/coverage constraint.
  - Weights are per-tenant config (F63), deterministic (same inputs+weights → same schedule), with documented defaults and a documented cap so fairness cannot explode labor cost.
  - The explanation layer (F13) can state the fairness trade-off for an assignment; equity convergence over a window is reported and tested at a future date.

### CS-082 — Certification & work-permit expiry tracking (fail-closed)
- **Feature:** [F77](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Done (2026-11-30) · **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Outcome:** Migration `0036` adds `employee_credentials` with a GiST overlap exclusion and backfills open-ended `food_protection` credentials from the legacy flag. The solver uses `has_valid_credential` to enforce half-open, tenant-local validity for FPC coverage and minor permits, failing closed on missing or expired credentials while preserving the CS-092 objective of 38300. Managers can list and add credentials at `/employees/{id}/credentials` and view 30/7-day warnings at `/credentials/expiring`, and employees can read their own credentials at `/me/credentials`, with UI for both roles. Verified `minor_work_permit` data entry is deferred because the roster has no permit source. PostgreSQL at `0036` passed credential CRUD, RLS self-scope, overlap rejection, expiry tiers, backfill, and migration round-trip. Offline solver tests covered missing and expired FPC credentials, validity boundaries, expired minor permits, and the objective regression. The CS-068 isolation gate passed 14/14, and observability, traceability, BUG-031, BUG-019, and CS-075/CS-076/CS-074 regressions passed. [F77.ac4–ac8](./docs/sdd-cs082.md)
- **Description:** Catch expiring FPC/minor permits before they become violations.
- **Detailed specifications:**
  - New `employee_credentials` (type, `DATERANGE` validity, doc reference), RLS by tenant/employee.
  - On the shift date, an **expired** required credential (half-open, tenant-local, mirroring CS-013b) removes the employee from the constraint that needs it (FPC coverage, minor eligibility) — fail-closed; a missing credential is treated as absent, never assumed valid.
  - Warn at configurable thresholds (30/7 days) reusing the waiver-expiry warning tiers; boundary tested at a future date.

### CS-083 — Payroll / HCM export contract + reconciliation
- **Feature:** [F78](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~4d (est.)
- **Description:** Export reconciled, auditable pay with real hours behind the premiums.
- **Detailed specifications:**
  - Combine actual hours (F73), scheduled hours, and F10 premiums/OT/spread/call-in per employee/day into a per-(tenant, period) idempotent export through the F16 n8n workflow selected in CS-011.
  - Reconcile: Σ exported hours == Σ approved `time_entries`; mismatch fails the export (fail-closed). Each premium line cites its `Labor_Rules` rule_id.
  - An unapproved punch or open period cannot be exported; a corrected punch after export forces a versioned re-export with a diff; mid-period rule changes (F28) attributed to the correct date range.

### CS-084 — Employee PII encryption, read-audit & retention
- **Feature:** [F79](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Protect employee SSN/address at rest with auditing and retention.
- **Detailed specifications:**
  - Encrypt SSN/address at rest (column/envelope, decrypted only where needed — mirror `tenant_secrets`); `SELECT *` by `app_rw`/`app_ro` never returns plaintext and a keyless dump yields ciphertext (verify with the F43 backup round-trip).
  - Every PII-field read is audited (who/when/field/employee); masked display is default; unmasking is an explicit audited action.
  - Configurable retention purges/anonymizes on schedule and on an F69 delete; the purge is verifiable. **Raise to P1 before any real employee PII is loaded.**

### CS-085 — Forecast accuracy & drift monitoring
- **Feature:** [F80](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Description:** Track predicted-vs-actual continuously; catch drift early.
- **Detailed specifications:**
  - Compute MAPE per category-hour against **actuals** (F73) + real sales over time; a breach of the F5 acceptance band raises an alert (F40) with the OTel metrics from F37.
  - Detect input/prediction drift and surface it before it degrades schedules.
  - Every served forecast records its model-registry version (ties to CS-086).

### CS-086 — Gated retraining, model registry & rollback
- **Feature:** [F80](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~4d (est.)
- **Description:** Improve the model safely, never silently.
- **Detailed specifications:**
  - Reproducible scheduled/triggered retraining; a candidate is **promoted only if it beats the incumbent** on the held-out F5 band, else the incumbent stays and the attempt is logged.
  - Per-tenant model registry (versioned artifacts, promotion/rollback in one audited action); a tenant with thin data falls back to the shared/seed model, flagged.
  - A retrain on a thin/biased recent window cannot silently replace a good model (the gate blocks it).

---

## Defects — found by code test pass (2026-11-12)

Bugs and unhandled corner cases found by reading + exercising the committed `data/*.py` scripts against
the real workbooks (all four validators PASS today — these are latent defects the current green state
hides). Each is written **SDD-first**: the *Specification* is a failing test to add to the relevant
`validate_*.py` (or a new `test_*.py`) **before** any code change, so the fix is proven by a red→green
test, per `test/SKILL.md`. Reproductions below were run and confirmed; resolved items record their
closing regression evidence.

### BUG-001 — `build_roster_fields.py` crashes / mis-allocates when the adult÷minor partition drifts
- **Feature:** [F2](./FEATURES.md) (regression risk in CS-002/CS-003) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Fixed (2026-11-12) — proportional, largest-remainder allocation now derives quotas from
  live cohort counts; it enforces the five-adult feasibility floor before any workbook mutation. Covered
  by `data/test_bug_regressions.py` (`F2.ac1`–`F2.ac3`).
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~1d (est.)
- **Description:** The generator hard-codes the home-store quotas `adult_quota={5:12,8:12,3:8}` (sum 32)
  and `minor_quota={5:3,8:3,3:2}` (sum 8) and fills each store by **positional slicing**
  `pool[k:k+n]`. These constants silently assume the roster partitions into **exactly 32 adults + 8
  minors**. That split is a function of each employee's DOB and the frozen `AS_OF = 2026-11-12`. If any
  of those change — an employee is added/removed/edited, or `AS_OF` is ever advanced — the counts shift
  and the code fails **two different ways**, neither guarded:
  - **Overflow (≥33 adults):** the surplus employee is never placed into `by_store`, so it never
    receives `role`/`skill_level`/etc., and the write loop `ws.cell(..., e[name])` raises
    **`KeyError: 'role'`** — an uncaught crash, mid-write, after PII has already been split out.
  - **Underflow (≤31 adults or a store short):** a store silently gets fewer crew than its quota,
    dropping it below the solver-feasibility floor (≥3 key-holders / ≥2 skill-3 baristas / ≥4 FPC),
    which only surfaces later as a `validate_roster_fields.py` check-E FAIL with no pointer to the cause.
- **Reproduction (verified 2026-11-12):**
  - `age_on(dob, AS_OF)` gives **32 adults / 8 minors** at `AS_OF=2026-11-12` **and** `2027-06-01`, but
    **33 / 7** at `2028-01-01` (one employee crosses 18) — so the quotas are correct only for a window.
  - Simulating 33 adults through the exact quota/slice logic leaves `employee_id=32` unplaced and the
    write loop raises `KeyError: 'role'`.
- **Specification (write these tests first — they must fail on today's code):**
  - A test that feeds a roster of 33 adults (or sets `AS_OF=2028-01-01`) and asserts
    `build_roster_fields.main()` **either places every employee or raises a clear, typed error**
    (e.g. `SystemExit("roster partition 33/7 ≠ quota 32/8 — update quotas")`), never a bare `KeyError`.
  - A test asserting `sum(adult_quota.values()) + sum(minor_quota.values()) == len(employees)` and that
    every tracked `employee_id` ends up with all 15 `NEW_COLS` populated (no blank scheduling cells).
- **Proposed fix:** derive quotas from the actual adult/minor counts (proportional split with a
  documented remainder rule) instead of hard-coding; assert total coverage before writing; fail closed
  with a descriptive message if a store would drop below its feasibility floor.
- **Risk if unfixed:** the "regenerate the roster deterministically" guarantee (a core project
  principle) breaks the first time the staff list or the as-of date changes.

### BUG-002 — Calibration silently treats unknown product categories as **zero labor** (shared validator blind spot)
- **Feature:** [F5](./FEATURES.md) (CS-008) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-12) under **CS-009** — `assert_category_coverage` fails closed in `calibrate_standards.py`; `validate_calibration.py` check **F** asserts coverage independently (D3); regression test `test_ac4_calibration_refuses_unknown_category`.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** In `calibrate_standards.py → throughput_capacity`, per-line labor is
  `r.transaction_qty * sec.get(r.product_category, 0)` — any sales `product_category` **absent from
  `Throughput_Standards`** contributes **0** labor-seconds, understating modeled peak load and making
  the capacity-feasibility check pass too easily (it would under-scale `seconds_per_unit`).
  `validate_calibration.py` recomputes capacity with the **identical** `sec_by_cat.get(cat, 0)` fallback
  (line ~71), so the validator shares the blind spot and cannot catch it. A renamed category, a stray
  whitespace/casing difference, a NaN, or a genuinely new product line would all slip through silently.
- **Reproduction (verified 2026-11-12):** today `sales_categories − throughput_categories = {}` and 0
  NaN, so the defect is dormant — but both the generator and its validator use `.get(cat, 0)`, so the
  guard that *should* catch a mismatch is the very thing that swallows it.
- **Specification (write first):**
  - A test asserting **every** distinct non-null `product_category` in `coffee_shop_sales.xlsx` is a key
    in `Throughput_Standards` (set-equality or subset), failing loudly if sales contains an unmapped
    category — add it to `validate_calibration.py` as a new check **F**.
  - A unit test that injects a synthetic `"Smoothies"` sales row and asserts calibration **raises**
    (fail-closed) rather than scoring its labor as 0.
- **Proposed fix:** replace `.get(cat, 0)` with an explicit coverage assertion (raise/`SystemExit`
  listing the unmapped categories) in both the generator and the validator.
- **Risk if unfixed:** a future taxonomy change (CS-009) or POS feed (CS-049) silently corrupts the
  capacity anchor, and the validator reports PASS.

### BUG-003 — `calibrate_standards.py` is not idempotent and has no re-run guard
- **Feature:** [F5](./FEATURES.md) (CS-008) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Fixed (2026-11-12) — `refuse_if_already_calibrated` aborts before any mutation when an
  applicable row is already calibrated. Covered by `data/test_bug_regressions.py` (`F5.ac1`–`F5.ac3`).
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~1d (est.)
- **Description:** The script reads `seconds_per_unit` / overhead **from the same sheet it then
  overwrites**, and flips `basis`→`CALIBRATED` in place. A second run (without a prior
  `git restore data/coffee_shop_labor_standards.xlsx`) re-reads the **already-scaled** seconds and
  re-amortizes + re-scales them a second time, and appends a **duplicate** block of `CAL-####`
  `Calibration_Log` rows. There is no "already calibrated → abort/no-op" guard; the only safeguard is a
  human remembering the README note. For a pipeline whose whole premise is deterministic, reproducible
  regeneration, a generator that corrupts its own output on a second invocation is a real trap.
- **Reproduction (by construction):** `basis` is `CALIBRATED` in the committed workbook after CS-008;
  re-running the script consumes those calibrated values as if they were the raw baseline (double
  application) and grows `Calibration_Log` by another full set of rows each time.
- **Specification (write first):**
  - A test that runs calibration **twice** on a temp copy and asserts the resulting workbook bytes /
    the `Throughput_Standards` values / the `Calibration_Log` row count are **identical** to a single
    run (idempotency), OR that the second run exits non-zero with a clear "already calibrated" message.
- **Proposed fix (either):** (a) read the **raw baseline** from an immutable source (a separate
  `*_baseline` sheet or a committed constants block) rather than the mutable output; or (b) detect
  `basis == CALIBRATED` and refuse to re-apply unless `--force`, upserting (not appending) log rows by
  `(table,row_key)`.
- **Risk if unfixed:** an accidental double-run (CI, a teammate, a rebase) silently biases every
  downstream forecast/cost number with no error.

### BUG-004 — Weather multipliers compound multiplicatively when conditions co-occur
- **Feature:** [F5](./FEATURES.md)/[F9](./FEATURES.md) (CS-008 → CS-014) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-13, `9151e2f`) — `weather_adjustment` applies a single **dominant** independently-estimated effect (never a compound product); covered by `test_weather_adjustment.py` (D5)
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** The multipliers are documented as **independently estimated** (each condition's ratio
  measured on its own against the normal-day baseline — overlap is a stated limitation). But the
  back-test `pred()` applies them by looping every matching condition and multiplying:
  `p *= mult` per hit. A day that is simultaneously RAIN **and** COLD gets `base × mult_rain × mult_cold`
  — a compounded adjustment the estimation never justified (the single-condition ratios already each
  absorb the co-occurring weather). This over/under-shoots on multi-condition days. It is **masked
  today** only because the gate keeps all four multipliers unapplied; it becomes a live forecasting
  error the moment any multiplier is applied (richer data in CS-014).
- **Specification (write first):**
  - A test asserting that for a row matching N conditions, the applied adjustment equals the project's
    **chosen** combination rule (e.g. the single dominant condition, or an explicitly additive/blended
    rule) — **not** the naïve product — pinning the intended semantics before CS-014 reuses `pred`.
- **Proposed fix:** pick and document a combination rule (dominant-condition, or capped blend) and
  implement it in one shared helper used by both the back-test and the runtime forecaster.
- **Risk if unfixed:** CS-014 inherits a silent multi-condition bias on exactly the extreme days that
  matter most for staffing.

### BUG-005 — ETL `null()` coerces every whole-number value to `int`, corrupting zero-padded identifier strings
- **Feature:** [F44](./FEATURES.md) (CS-044) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — declared `Staff_PII` text-column read policy preserves textual identifier values through `read_snapshot`; regression coverage also retains integer-column coercion. Excel cells stored numerically remain intrinsically unable to retain a discarded leading zero.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** `scripts/etl_excel_to_postgres.py → null()` returns
  `int(value) if isinstance(value, float) and value.is_integer() else value`. The coercion is applied by
  **value shape, not by target column type**, so any field that *looks* numeric but is semantically a
  string is silently converted to an integer before it reaches the typed Postgres column. The clearest
  victim is `employee_pii.zipcode`: all 40 rows are coerced to `int` (verified). A New-England ZIP such
  as `02134` becomes `2134` — the leading zero is lost on write to a text column, silently and with no
  error. The same hazard applies to any zero-padded or long numeric-looking identifier (SSN, phone,
  external POS codes).
- **Reproduction (verified 2026-11-12):** `read_snapshot(include_pii=True)` → every `zipcode` is
  `type int`; current fixtures are all NYC (`10001`…`11215`) so no leading zero is lost **today**, but
  the coercion itself is unconditional. Inject a `02134` ZIP → stored value becomes `2134`.
- **Specification (write first):**
  - A test asserting that identifier/text-destined fields (`zipcode`, `ssn`, any column typed `text` in
    migration `0001`) retain their **string** form through `read_snapshot`, including leading zeros — a
    `02134` fixture must round-trip as `"02134"`, never `2134`.
- **Proposed fix:** coerce by **declared target column type** (drive from the migration's column types, or
  an explicit per-field policy), not by `value.is_integer()`. Numeric columns int-ify; text columns keep
  the string. Never apply a blanket shape-based transform to values bound for text columns.
- **Risk if unfixed:** silent PII/address corruption the moment real employee data outside NYC is loaded,
  or a POS feed (CS-049) brings zero-padded product codes — with the loader reporting success.

### BUG-006 — ETL `columns()` infers the column set from `data[0]` only; keys unique to later rows are silently dropped
- **Feature:** [F44](./FEATURES.md) (CS-044) · **Priority:** P1 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-13, `9151e2f`) · **Pattern:** D8 — `columns()` now returns the **union of keys across all rows** (`list(dict.fromkeys(...))`); covered by `test_columns_are_the_union_of_every_row`.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** `columns(rows)` returns `list(rows[0])` — the keys of the **first row only**.
  `copy_stage` then stages/COPYs just those columns and `upsert` inserts only them, writing `row.get(c)`
  for each. Any key that appears on a **later** row but not on row 0 is dropped from the load entirely,
  with no error. The `read_snapshot` path adds keys per-row conditionally (`labor_rules` sets
  `value_text`/`notes` only when a value fails the time regex, lines ~164-169), so a row-0-without /
  row-N-with divergence is one data change away.
- **Reproduction (verified 2026-11-12):** `columns([{"a":1},{"a":2,"b":99}])` → `["a"]`; the `b=99` cell
  is silently excluded from COPY. Current workbooks are homogeneous (every sheet column present on every
  row, confirmed), so nothing is dropped **today**.
- **Specification (write first):**
  - A test that stages a two-row snapshot where only the second row carries an extra populated column and
    asserts that column's value **reaches the target** (or that the loader raises on a ragged snapshot) —
    never a silent drop.
- **Proposed fix:** compute the column set as the **union of keys across all rows** (or assert all rows
  share row 0's keys and fail loudly on a ragged snapshot). Do not infer a table's schema from a single
  sampled row.
- **Risk if unfixed:** a future workbook or transform that populates a column on only some rows loads a
  partial table and passes every count check (the dropped column isn't a key).

### BUG-007 — ETL `validate_snapshot` never validates `employee_pii` (key/null checks skip the most sensitive table)
- **Feature:** [F44](./FEATURES.md) (CS-044) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-13, `9151e2f`) · **Pattern:** D9 — `validate_snapshot` now iterates `set(snapshot.tables) & set(KEYS)` (derived from the load, not a parallel `PUBLIC_TABLES` list), so `employee_pii` is validated; covered by `test_duplicate_private_employee_is_rejected_before_load`.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** The pre-load key/null-uniqueness loop iterates `PUBLIC_TABLES & set(snapshot.tables)`,
  and `employee_pii` is **not in `PUBLIC_TABLES`** (verified `False`). So when `--include-pii` is set, the
  one table carrying SSNs and addresses is the one table whose natural key (`tenant_id, employee_id`) is
  **not** checked for duplicates or nulls before mutation. It still fails closed at the DB PK, but that
  contradicts F44.ac4's "validate before any database mutation" contract — and does so for PII.
- **Reproduction (verified 2026-11-12):** `"employee_pii" in PUBLIC_TABLES` → `False`; a duplicate or
  NULL PII `employee_id` would pass `validate_snapshot` and only surface as a DB error mid-load.
- **Specification (write first):**
  - A test injecting a duplicate (and a NULL) `employee_id` into an `include_pii=True` snapshot and
    asserting `validate_snapshot` **raises** — i.e. the validator's table set covers **every** table that
    gets loaded, PII included.
- **Proposed fix:** validate the full set of tables present in the snapshot (derive the validated set from
  `KEYS`/`LOAD_ORDER`, not a separate `PUBLIC_TABLES` constant that can drift), so no loaded table escapes
  the key/null check.
- **Risk if unfixed:** the validator's coverage silently diverges from what the loader writes; the
  "validate first" guarantee is false for new or restricted tables.

### BUG-008 — ETL derives `shifts`/`schedules` one-row-per-eval, aborting on the normal many-evals-per-shift case
- **Feature:** [F44](./FEATURES.md) (CS-044) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-13, `9151e2f`) · **Pattern:** D1 — `derive_legacy_schedule_rows` builds `shifts` from a **set** of `(shift_id, schedule_id)`, so many evaluations per shift collapse to one row instead of aborting on a duplicate key.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** `t["shifts"]` is built one row per `rule_eval_log` row carrying a `shift_id`
  (lines ~176-177). `shifts`'s natural key is `(tenant_id, shift_id)`, so two rule evaluations for the
  **same** shift — the normal case, since many rules are evaluated per shift — produce duplicate keys and
  `validate_snapshot` aborts the whole load. The derivation implicitly assumes ≤1 eval per shift.
- **Reproduction (verified 2026-11-12):** current `Rule_Eval_Log` has exactly **1** row with a `shift_id`
  (1 shift, 0 duplicates), so the path is effectively untested; a realistic multi-eval log would raise
  `duplicate natural key`.
- **Specification (write first):**
  - A test with two `rule_eval_log` rows sharing one `shift_id` asserting the snapshot yields **one**
    `shifts` row (deduped) and a valid `schedules`/`shifts` set — not a duplicate-key abort.
- **Proposed fix:** derive `shifts` (and `schedules`) from the **distinct** `shift_id`/`schedule_id`
  values across the eval log, mirroring how `schedules` is already built from a set.
- **Risk if unfixed:** the ETL cannot load any realistic rule-evaluation history; the derivation is a
  1-row stub.

### BUG-009 — ETL orphan-delete for the global `weather_codes` uses `scope = TRUE`, clobbering across tenants
- **Feature:** [F44](./FEATURES.md) (CS-044) · **Priority:** P3 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-13, `9151e2f`) · **Pattern:** — `tables_to_prune` excludes `weather_codes` (and any global reference table) from the per-tenant orphan-delete, so a tenant load can never prune shared reference data.
- **Developer:** Unassigned · **Found:** 2026-11-12 · **Duration:** ~0.5d (est.)
- **Description:** The post-load orphan-delete (line ~265) removes target rows absent from the current
  load. For every tenant-scoped table the scope is `t.tenant_id = %s` (safe), but for the global
  `weather_codes` the scope is `TRUE` — it deletes **all** codes not in this load. Single-tenant today
  that is intended, but once a second tenant loads a different code subset (F60+ multi-tenancy), its load
  deletes codes the first tenant relies on. A shared reference table shouldn't be pruned by a
  single-tenant ETL run.
- **Reproduction (by construction):** two sequential loads with differing `Weather_Codes` sheets leave
  only the second load's codes; the first tenant's extra codes are gone.
- **Specification (write first):**
  - A test (or documented decision) pinning that a global reference load is **upsert-only** (no delete),
    or is explicitly owned by a single global-admin path — not pruned by a per-tenant ETL run.
- **Proposed fix:** make `weather_codes` upsert-only in the per-tenant ETL (skip the orphan-delete for
  global tables), or gate global-table pruning behind an explicit `--manage-global-refs` flag.
- **Risk if unfixed:** the first multi-tenant load silently removes another tenant's weather reference
  data.

### BUG-010 — Compliance pre-judge vocabulary check halts on superseded / foreign-jurisdiction rules
- **Feature:** [F10](./FEATURES.md) (CS-013) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — vocabulary validation is scoped to structurally in-force, in-jurisdiction rules while remaining fail-closed for applicable current rules.
- **Developer:** Unassigned · **Found:** 2026-11-13 · **Duration:** ~0.5d (est.)
- **Description:** Commit `6e39b61` moved the unsupported-vocabulary guard in
  `compliance/engine.py → judge()` so it now runs over **every** rule in the snapshot before any
  applicability filter. The intent was correct (an unsupported rule must not be hidden by an inapplicable
  employer flag — the old check only scanned `applicable` rules, so a flag/age/school/season/trigger
  filter could swallow a rule the engine cannot handle). But `load_snapshot` loads the **entire**
  `labor_rules` table, and effective-dating deliberately retains superseded rows. The new check therefore
  raises `ComplianceConfigError: unsupported rule vocabulary` for rules that can **never** bind this shift:
  a superseded rule (`effective_to` in the past), a future-dated rule (`effective_from` ahead), or a rule
  for a jurisdiction the tenant does not operate in. One such row halts **all** compliance evaluation for
  the tenant.
- **Reproduction (verified 2026-11-13):** a snapshot with a supported current rule plus
  (a) a rule `effective_from=2019-01-01, effective_to=2020-01-01` with `metric="legacy_metric"`, or
  (b) a `CA-STATE` rule with unknown vocab while the tenant is NY — each raises
  `unsupported rule vocabulary ['OLD-2019' | 'CA-ONLY']` instead of evaluating the shift. **Latent today:**
  the live `labor_rules` table has 31 rows, 0 superseded, 0 future-dated, jurisdictions all NY/NYC/US-FED,
  so nothing triggers it yet — it fires the first time effective-dating produces a superseded row (a core
  CS-013 feature) or a multi-jurisdiction tenant lands (F60+).
- **Specification (write first):**
  - A test with a supported in-force rule **plus** a superseded (`effective_to` past) rule and a
    foreign-jurisdiction rule, both carrying unsupported vocabulary, asserting evaluation **succeeds** on
    the applicable rule and does **not** raise.
  - A test preserving `6e39b61`'s intent: an **in-force, in-jurisdiction** rule whose vocabulary is
    unsupported but which is filtered out by an employer flag must still **raise** (the hole the commit
    closed stays closed).
- **Proposed fix:** scope the pre-judge vocabulary check to rules that pass the **structural** filters
  (`_in_force` + `_jurisdiction_ok`) — rules that could bind for *some* employee this period — rather than
  the full snapshot or only the fully-`applicable` set. Keep it ahead of the employee-specific filters
  (flag / age / school / season / trigger) so a rule hidden by those still fails closed.
- **Risk if unfixed:** the first superseded rule or multi-jurisdiction tenant makes the compliance engine
  refuse every shift — a hard outage of the legality service — on data the design explicitly supports.

### BUG-011 — `_validate_proposal_times` ignores `week_shifts` / `breaks`; naive datetimes assume server-local tz
- **Feature:** [F10](./FEATURES.md) (CS-013) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — every shift, week-shift and break interval is required to be timezone-aware and positive.
- **Developer:** Unassigned · **Found:** 2026-11-13 · **Duration:** ~0.5d (est.)
- **Description:** The guard `_validate_proposal_times` added in `6e39b61` rejects a timezone-naive or
  `end_at <= start_at` **main** shift, but it does not look at the secondary timestamp inputs — the
  `ShiftSpan`s in `proposal.week_shifts` and the `Break`s in `proposal.breaks`. Those datetimes flow into
  `_week_hours`, `_rest_gap`, `_day_hours`, `_span_hours`, `_midway_break`, and `_break_minutes_inside`,
  all of which call `.astimezone(zone)`. In Python, `.astimezone()` on a **naive** datetime silently
  interprets it as **server-local** time rather than raising. On any host whose local timezone differs
  from the tenant's, weekly-hours totals and meal-window placement are then computed against the wrong
  wall clock — the exact UTC-vs-local hazard the engine's own AC5 test pins for the main shift, left open
  for the inputs that feed the weekly and break rules.
- **Reproduction (verified 2026-11-13):** a proposal with a **naive** `ShiftSpan` in `week_shifts`
  evaluates a `hours_per_week` rule with **no raise**; a proposal with a **naive** `Break` evaluates a
  `break_minutes` meal rule with **no raise**. Both should fail closed on the contract violation.
  **Latent today:** current callers pass tz-aware datetimes.
- **Specification (write first):**
  - A test asserting `evaluate` **raises** `ComplianceConfigError` when any `week_shifts` `ShiftSpan`
    start/end is timezone-naive.
  - A test asserting the same for a timezone-naive `Break` start/end.
  - (Optional) a test that a `ShiftSpan`/`Break` with `end <= start` is rejected, matching the main-shift rule.
- **Proposed fix:** extend `_validate_proposal_times` to assert tz-awareness (and `end > start`) for every
  `week_shifts` and `breaks` datetime, reusing the same check applied to the main shift.
- **Risk if unfixed:** a scheduler on a UTC (or any non-tenant-tz) host silently miscomputes weekly hours
  and meal-break compliance for shifts whose secondary inputs arrive naive — wrong legality with no error.

### BUG-012 — PgBouncer healthcheck requires `bash`, which the pinned image does not contain
- **Feature:** [F43](./FEATURES.md) (CS-043) · **Priority:** P0 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — the `pg_isready` healthcheck is image-native; isolated Compose regressions verify healthy services and a closed-port failure.
- **Developer:** Unassigned · **Found:** 2026-11-13 · **Duration:** ~0.5d (est.)
- **Description:** The tracked `docker-compose.yml` declares PgBouncer healthy only when this command
  succeeds: `timeout 2 bash -c '</dev/tcp/127.0.0.1/6432'`. The pinned
  `edoburu/pgbouncer:v1.23.1-p2` image intentionally ships a minimal userspace and does **not** include
  `bash`. Docker therefore records every probe as `timeout: can't execute 'bash': No such file or
  directory`, leaving the service permanently `unhealthy` even though PgBouncer has started and clients
  can execute SQL through port 6432. This is not cosmetic: F43 AC1 promises that both services become
  healthy, and downstream Compose `depends_on: condition: service_healthy`, CI gates, and an operator's
  readiness decision must treat an unhealthy pooler as unavailable.
- **Reproduction (verified 2026-11-13):** `docker compose ps` reports PostgreSQL as healthy and PgBouncer
  as unhealthy. `docker inspect --format '{{range .State.Health.Log}}{{.Output}}{{end}}'
  coffeeshop-pgbouncer-1` returns the missing-`bash` error repeatedly, while a psycopg connection to
  `localhost:6432/coffeeshop` succeeds.
- **Specification (write these tests first):**
  - A Compose/lifecycle test starts the pinned services and asserts the `postgres` **and** `pgbouncer`
    containers reach `healthy` within the configured retry window; a merely-running PgBouncer container
    is not sufficient.
  - The PgBouncer health command must use an executable that exists in the pinned image and validate an
    actual listener or authenticated lightweight query, not only container process existence.
  - An adversarial test temporarily targets an unused listener/incorrect port and asserts PgBouncer becomes
    unhealthy; the replacement probe must not turn every configuration error into a false positive.
  - The test must report the container health log on timeout so the missing binary, authentication failure,
    DNS failure, and closed listener are distinguishable.
- **Proposed fix:** replace the shell-specific probe with a POSIX-available command supplied by the image
  (or an authenticated PgBouncer-native query via its installed client), pin the probe to `127.0.0.1:6432`,
  and prove it both passes for the real service and fails for a closed/wrong port. Do not install `bash`
  ad hoc into the runtime image merely to retain a brittle `/dev/tcp` probe.
- **Cross-references:** F43 AC1, `docker-compose.yml`, CS-043 lifecycle validation, PgBouncer image
  contract, and CI service-readiness checks.
- **Risk if unfixed:** every fresh environment advertises a failed data plane despite a listening pooler;
  automated deployments may block forever or operators may normalize/ignore an unhealthy signal and miss
  a real subsequent outage.

### BUG-013 — Compliance session setup uses non-local `SET ROLE`, leaking privileges across PgBouncer transaction-pool backends
- **Feature:** [F43](./FEATURES.md) + [F10](./FEATURES.md) (CS-043 / CS-013) · **Priority:** P0 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — session setup requires a transaction and uses transaction-local role and tenant state; PgBouncer commit/rollback regressions pass.
- **Developer:** Unassigned · **Found:** 2026-11-13 · **Duration:** ~0.5d (est.)
- **Description:** `coffee-scheduler/compliance/engine.py → prepare_session()` executes `SET ROLE app_rw`,
  then sets the tenant GUC with `set_config('app.tenant_id', ..., true)`. PgBouncer is configured for
  **transaction pooling**, so a backend is returned to the pool after commit/rollback. The `true` GUC is
  transaction-local and clears correctly, but `SET ROLE` is session-scoped. With PgBouncer's default
  `server_reset_query_always = 0`, the next client assigned that backend inherits `current_user = app_rw`
  even if it never requested a role. Current RLS remains fail-closed when the tenant GUC is absent, so the
  observed path exposes zero rows rather than another tenant's rows; nevertheless, authorization state
  leaks and a future policy/change that relies on role separation can convert this into cross-client access.
  It also violates F43 AC4's explicit transaction-local role/session contract.
- **Reproduction (verified 2026-11-13):** connect through PgBouncer on `6432`, begin a transaction, call
  `prepare_session(..., tenant_id)`, commit, then obtain a fresh pooled connection without calling
  `prepare_session`. `SELECT current_user` can return `app_rw`, proving role state outlives the request.
  `SELECT current_setting('app.tenant_id', true)` is empty, which explains why the current RLS predicate
  still returns no tenant rows.
- **Specification (write these tests first):**
  - A two-client PgBouncer integration test runs `prepare_session` for client A, commits, then opens client
    B without preparation; client B must see its authenticated baseline role and no tenant context.
  - Within one explicit transaction, the compliance engine must set both `SET LOCAL ROLE app_rw` and
    `set_config('app.tenant_id', tenant_id, true)` before repository reads/writes; it must successfully
    read/write only that tenant's permitted rows.
  - After commit **and** after rollback, a subsequent pooled transaction must have neither `app_rw` role
    elevation nor a tenant GUC. Test both paths because failed compliance evaluations are expected.
  - An adversarial test calls the engine outside the transaction wrapper and asserts a descriptive failure
    rather than silently issuing session-scoped role changes.
  - The test must use PgBouncer port `6432`, not a direct PostgreSQL connection, so it detects the actual
    pooling behavior.
- **Proposed fix:** make `prepare_session` require an active transaction and replace `SET ROLE app_rw` with
  `SET LOCAL ROLE app_rw`; retain `set_config(..., true)` in that same transaction. Add a narrow database
  session helper so every compliance read/log write follows this ordering. Do **not** rely solely on
  `server_reset_query_always = 1`: reset configuration is defense in depth, while transaction-local SQL
  is the application-level correctness guarantee.
- **Cross-references:** F43 AC4, F10/CS-013 compliance engine, `tenant_isolation` RLS policy in migration
  `0001`, `docker-compose.yml` PgBouncer transaction mode, and CS-045 future repository layer.
- **Risk if unfixed:** a pooled backend can carry privileges from one client to another. The current tenant
  GUC limits impact, but the system's authorization model becomes fragile, non-compositional, and unsafe to
  extend.

### BUG-014 — Rules-admin verification gate keys off the merged `after` state, not the edit
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Fixed (2026-11-14) — verification gates evaluate the proposed transition and require newly supplied rationale/evidence where required.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** `compliance/rules_admin.py → _verification_gate(before, after)` decides purely from the
  merged `after` row (`after = before + changes`) and never checks whether the **edit** actually touched
  `enforcement` or `verification_status`. Because the "design-decision rationale" is read as
  `rationale = bool(after['notes'])` and the "verified source" as merely non-empty
  `source_citation` **and** `source_url` (not actually `VERIFIED`), three wrong outcomes follow:
  1. **AC6 bypass (security/compliance):** a rule with **pre-existing** `notes` can be switched to a
     blocking `enforcement` (`HARD`/`PROCESS`) while still unverified **without any new justification** —
     the gate treats the inherited note as the rationale. 22 of 31 seed rules carry notes, so the bypass is
     broadly available. AC6 requires this to be blocked.
  2. **Over-block (usability):** editing an **unrelated** field (e.g. `priority`) on a rule that is already
     `HARD` + not-`VERIFIED` **and** has no notes is rejected with "design decision required…", so a typo
     fix is impossible without re-justifying.
  3. **AC2 over-fire (usability):** editing an unrelated field on an already-`VERIFY`, non-blocking rule is
     rejected with "rule not yet verified; verify in CS-021 first.", even though the edit changed neither
     status nor enforcement.
- **Reproduction (verified 2026-11-14, pure `_verification_gate`):**
  - `SOFT_COST→HARD` on an unverified rule with pre-existing notes → **ALLOWED** (should be BLOCKED).
  - edit `priority` only on a HARD+unverified no-notes rule → **BLOCKED** (should be ALLOWED).
  - edit `value_text` only on a VERIFY non-blocking rule → **BLOCKED** (should be ALLOWED).
- **Specification (write first):**
  - A test asserting the gate fires **only** when `enforcement` or `verification_status` is in `changes`
    and the edit introduces a blocking/unverified transition.
  - A test that the justification must come from **this** edit: a `HARD`-making edit with no new
    `source_citation`/`source_url`/`notes` in `changes` is **blocked** even if the row already had notes.
  - A test that an unrelated-field edit on a `HARD`+unverified or `VERIFY` rule is **allowed**.
- **Proposed fix:** gate on the **transition** — compute `blocking_introduced = after.enforcement ∈ BLOCKING
  and ('enforcement' in changes or 'verification_status' in changes)`; require the rationale/source to be
  present in `changes` (not inherited); and define "verified source" as an actually-`VERIFIED` citation,
  not two non-empty strings.
- **Risk if unfixed:** managers silently promote unverified rules to legally-binding `HARD` with no audit
  justification (defeats the assumption-vs-law guard F34 exists to enforce), while legitimate edits are
  blocked.

### BUG-015 — AC3 effective-date overlap is unreachable with unbounded coverage validity, and its "overlap = conflict" semantics are suspect
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Fixed (2026-11-14) — reconciliation detects coverage date gaps and handles unbounded validity as always-in-effect.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** `reconcile_for_admin` only evaluates the `effective_date_overlap` branch when a coverage
  row's `validity` is **bounded** (`validity.lower is not None or validity.upper is not None`). But the ETL
  (post wiring) sets **every** coverage row's `validity` to an **unbounded** `[,)` range, so the branch is
  now **unreachable on real data** — AC3's date-conflict can never fire. Separately, the branch treats an
  **overlap** of coverage-vs-law dates as a *conflict*, which is likely inverted: a coverage rule being in
  effect at the same time as the legal rule it cites is normal; the real conflict is a coverage window with
  **no** backing in-effect legal rule.
- **Reproduction (verified 2026-11-14):** `reconcile_for_admin(proposed, [proposed], [coverage with
  unbounded validity])` returns `[]` — no overlap conflict considered.
- **Specification (write first):**
  - A test with a **bounded** coverage validity that does **not** cover the legal rule's effective window,
    asserting the intended conflict is raised; and a test that an unbounded (always-in-effect) coverage row
    cited by an in-effect legal rule is **clean**.
  - Pin the intended semantics explicitly (gap vs overlap) before anyone builds UI on it.
- **Proposed fix:** decide and document the rule: flag a coverage window **not fully covered** by an
  in-effect, `VERIFIED` legal rule (gap), rather than flagging mere overlap; make the check independent of
  whether validity happens to be bounded.
- **Risk if unfixed:** AC3 reports `clean` for genuinely mis-dated coverage/law pairs — a silent
  false-negative in exactly the guard F34 advertises.

### BUG-016 — Rules-admin only ever reads/edits the latest effective-dated version of a rule
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Fixed (2026-11-14) — rules-admin reads and updates address the effective-dated version, not merely the latest `rule_id` row.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** `_rule_row` selects `... WHERE rule_id=%s ORDER BY effective_from DESC LIMIT 1`, so
  `get_rule`/`patch_rule` always act on the **newest** version of a rule_id. `list_rules` returns **every**
  version (each with an `etag` keyed on `effective_from`), but a PATCH of any older version fetches the
  latest as `before`, so the caller's `If-Match` (computed from the older row) never matches → **409
  Conflict**. Older effective-dated versions are therefore unviewable in detail and uneditable. Latent
  today (0 rules have >1 version) but effective-dating is a first-class F10/F47 feature.
- **Reproduction (by construction):** two `labor_rules` rows sharing a `rule_id` with different
  `effective_from`; `get_rule`/`patch_rule` on the older one is impossible (always targets the latest;
  PATCH → 409).
- **Specification (write first):** a test with two versions of one rule_id asserting both are individually
  viewable and editable (address the version, not just rule_id).
- **Proposed fix:** key the admin API on `(rule_id, effective_from)` (or a surrogate version id), not
  `rule_id` alone; `_rule_row`/UPDATE/etag must carry the version.
- **Risk if unfixed:** when rules are effective-dated, the admin silently edits the wrong (latest) row or
  refuses with a confusing 409.

### BUG-017 — Rules-admin RLS context is silently lost on an autocommit connection; a null tenant timezone crashes waiver listing
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P3 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-14) — autocommit session setup is rejected and invalid/missing tenant timezones produce typed validation failures.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** Every entry point calls `prepare_session` which uses **transaction-local** `SET LOCAL
  ROLE app_rw` + `set_config(..., true)`. These only persist within one open transaction. On an
  **autocommit** connection each statement is its own transaction, so the role/tenant GUC evaporate before
  the subsequent query — RLS context is lost (wrong role, or fail-closed zero rows) with no error. Nothing
  enforces or documents that the caller must pass a single non-autocommit transaction (the tests happen to).
  Separately, `list_waivers` with `today=None, tz=None` does `ZoneInfo(<tenants.timezone>)`; a null/empty
  tenant timezone raises an unhandled exception instead of a typed error.
- **Specification (write first):** a test that `prepare_session` on an autocommit connection raises a typed
  error (or the service opens its own transaction); a test that a tenant with null timezone yields a typed
  `ValidationError`, not a raw `ZoneInfoNotFoundError`.
- **Proposed fix:** assert `not conn.autocommit` in `prepare_session` (or wrap work in an explicit
  transaction); validate the tenant timezone and raise a typed error on null/unknown.
- **Risk if unfixed:** an integrator wiring the HTTP adapter with an autocommit pool gets silent
  cross-tenant-safe-but-empty results or a role bypass; a mis-seeded tenant 500s on waiver views.
- **Note:** related to [[BUG-013]] (session-role handling under pooling).

### BUG-018 — Rules-admin `source_url` handling: unverified citations satisfy the gate, every detail view makes a blocking external fetch, DNS-rebinding TOCTOU
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Fixed (2026-11-14) — verified-status evidence is required for the gate and rules-admin detail reads make no DNS or HTTP requests for manager URLs.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** Three issues around `validate_source_url` / `source_url`:
  1. **Gate too weak (ties to BUG-014):** `_verification_gate` accepts any non-empty
     `source_citation` + `source_url` as a "verified source" without checking the URL resolved 200 or the
     rule is `VERIFIED`, so AC6 can be satisfied with arbitrary unverified strings.
  2. **Blocking fetch on read:** `get_rule` calls `validate_source_url` (a live HTTPS `HEAD`, 3 s timeout)
     on **every** rule detail view, putting an external, latency-bound, failure-prone network call on the
     read path — a self-inflicted DoS/latency vector and a per-view outbound request.
  3. **DNS-rebinding TOCTOU:** the guard resolves the host and screens the IPs, then `urllib` re-resolves
     by hostname for the actual request, so a rebinding host can pass the screen and still be fetched
     (internal reach). Impact is bounded today (advisory; only the HTTP status is used, no body returned),
     but it is a real residual SSRF.
- **Specification (write first):** a test that a non-`VERIFIED` citation does **not** satisfy the LAW gate;
  a test that `get_rule` performs **no** network call (validation is explicit/deferred, or cached); a test
  that a rebinding/resolve-then-connect path cannot reach a private IP (pin the resolved IP for the request).
- **Proposed fix:** make `source_url` validation explicit/opt-in (not on every read) and cache
  `source_url_valid` + `verified_on`; require an actually-`VERIFIED` citation for the LAW gate; connect to
  the **pinned** screened IP (Host header preserved) to close the rebinding window.
- **Risk if unfixed:** AC6 is satisfiable with junk citations; rule views depend on an external host's
  availability; a determined actor can still probe internal hosts.

### BUG-019 — `test_rules_admin.py` has no `unittest.main()` → runs 0 tests when invoked as a script
- **Feature:** [F34](./FEATURES.md) (CS-034) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-24) · **Type:** Defect (tests silently do not run) · **Pattern:** —
- **Developer:** Claude · **Found:** 2026-11-14 · **Duration:** ~0.1d (est.)
- **Outcome:** `test_rules_admin.py` now inserts the package root on `sys.path` (it raised `ModuleNotFoundError` as a script, not just "zero tests") and ends with `unittest.main()`; the three siblings with the same missing-entrypoint defect (`test_bug051/052/053`) got the entrypoint too. New `test/test_bug019_test_harness_runnable.py` is a convention guard: every `test/test_*.py` must have an `if __name__ == "__main__":` entrypoint, and `test_rules_admin.py` is proven to run >0 tests as a script. Plan: [BUG-019 plan](./docs/plans/BUG-019-test-rules-admin-runnable.md). Test-only change; no production code touched.
- **Description:** `coffee-scheduler/test/test_rules_admin.py` defines 18 test methods but has **no**
  `if __name__ == "__main__": unittest.main()` block (every other test file in the repo has one). Its own
  docstring says to run it with `python3 coffee-scheduler/test/test_rules_admin.py`, but that invocation
  defines the classes and then exits 0 with **no output and zero tests run** — so the BUG-014..018
  regression tests silently guard nothing in the repo's normal (script) workflow. They only execute under
  `python3 -m unittest` discovery.
- **Reproduction (verified 2026-11-14):** `python3 coffee-scheduler/test/test_rules_admin.py` → no output,
  exit 0; `python3 -m unittest -v …test_rules_admin` → runs 18 tests, OK.
- **Specification (write first):** none needed — the fix *is* the runnability. Add a CI/convention check
  (or a tiny meta-test) that every `test_*.py` ends with a `unittest.main()` entrypoint.
- **Proposed fix:** append `if __name__ == "__main__":\n    unittest.main()` to `test_rules_admin.py`.
- **Risk if unfixed:** the F34 regressions appear green but never run as invoked; a future regression lands
  undetected.

### BUG-020 — F60: the `tenants` root table has no RLS → cross-tenant enumeration
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P1 · **Size:** S · **Pattern:** D2
- **Status:** ✅ Fixed (2026-11-14, migration `0004`) — `tenants` gets `ENABLE` RLS (not `FORCE`) + `tenant_self_isolation` policy (`id = NULLIF(current_setting('app.tenant_id', true),'')::uuid`). app roles see only their own tenant; owner/ETL still see all (ENABLE-not-FORCE is deliberate — `FORCE` would break the slug-resolving loader). `test_tenants_rls.py` 4 tests pass. Claude dev / Codex tests.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** F60/CS-060 scopes RLS to *domain* tables but leaves the **root `tenants` table**
  unprotected: `tenants` has `relrowsecurity=false, relforcerowsecurity=false` and `app_rw` holds `SELECT`
  on it. So any tenant's application session can read **every** tenant row — `slug`, `name`, `timezone`,
  `jurisdiction` — a direct cross-tenant information leak the isolation guarantee is supposed to prevent.
- **Reproduction (verified 2026-11-14):** as `app_rw` with `app.tenant_id = maven-demo`,
  `SELECT slug FROM tenants` returned **two** tenants (`maven-demo` and an injected `rival`). Expected: one.
- **Specification (write first):** a test that an `app_rw` session scoped to tenant A sees exactly **one**
  `tenants` row (its own) and cannot read tenant B's metadata.
- **Proposed fix:** enable+force RLS on `tenants` with a self-scoping policy
  (`id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`), **or** revoke `app_rw` SELECT on
  `tenants` and expose only the caller's tenant through a scoped view/function. Update F60.AC1/AC2 to name
  the root table explicitly.
- **Risk if unfixed:** tenants enumerate each other (competitor discovery, jurisdiction/config leakage) the
  moment a second tenant exists.

### BUG-021 — F60: default partitions of partitioned tables lack RLS/FORCE
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P2 · **Size:** S · **Pattern:** D2/D9
- **Status:** ✅ Fixed (migration `0007` + `db/partitions.py::ensure_partition_rls`; verified by `test_bug021_partition_rls.py` + the isolation gate — every partition child is `t|t`) · **Type:** Defect (isolation gap — latent, mitigated only by grant absence)
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** `transactions_default`, `weather_hourly_default`, and `rule_eval_log_default` (the catch-all
  partitions created by migration `0001`) have `relrowsecurity=false, relforcerowsecurity=false`, while
  F60.AC2 requires FORCE RLS on **every** domain table. A query through the partitioned *parent* is isolated
  (the parent has RLS+FORCE), but a **direct** read of a default partition is not. Today this is not
  exploitable — `app_rw` has **no grant** on the default partitions (direct read → `InsufficientPrivilege`)
  — so isolation currently rests on *grant absence*, not RLS, which is fragile defense-in-depth.
- **Reproduction (verified 2026-11-14):** `pg_class` shows the three `*_default` partitions with
  `rls=false, force=false`; direct `SELECT FROM transactions_default` as `app_rw` → permission denied (grant
  absence is the only thing stopping it).
- **Specification (write first):** a test asserting FORCE RLS is present on every partition (parent **and**
  each child, including default + future partitions), and that no app role can read a partition directly
  without RLS applying.
- **Proposed fix:** ENABLE + FORCE RLS and the `tenant_isolation` policy on each partition (default and
  per-period), and make the partition-creation path apply RLS to every new partition; never rely on grant
  absence alone.
- **Risk if unfixed:** any future grant to a partition, or a new non-RLS partition, becomes a silent
  cross-tenant read via direct partition access.

### BUG-022 — F60: RLS policy cast is not fail-closed for empty/invalid tenant context
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P2 · **Size:** XS · **Pattern:** D2
- **Status:** ✅ Fixed (migration `0006` `app_current_tenant()` STABLE helper + policy swap on every table; `data_access/session.py` UUID edge guard; F60.AC2 corrected to the function form; verified by `test_bug022_failclosed.py` + the isolation gate — empty/malformed context yields 0 rows, never a cast 500; and **catalog-driven** `test_bug022_catalog_failclosed.py` proves it across **all 42** `tenant_isolation` tables — 29 app_rw-readable return 0 rows on a malformed/empty/injection context, 0 cast errors, 13 grant-restricted from app_rw use the same `app_current_tenant()` helper — so a future table that reverts to the throwing inline form is caught, not just the hand-named ones) · **Type:** Defect (spec bug + unhandled edge; resolved and drift-guarded)
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** Two related gaps around the policy expression:
  1. **Spec bug:** F60.AC2 specifies the filter as `current_setting('app.tenant_id', true)::UUID`. With the
     GUC reset/`SET LOCAL ''`, that is `''::UUID` → `invalid input syntax for type uuid`, which **contradicts
     AC4's** "no context → zero rows." Migration `0001` already fixed the *implementation* with
     `NULLIF(current_setting(...), '')::uuid`, but the AC still mandates the throwing form.
  2. **Unhandled edge:** `NULLIF` only neutralizes the empty string. A middleware bug or hostile token that
     does `SET LOCAL app.tenant_id = '<non-uuid>'` makes **every** query raise a 500 on the cast — not the
     safe "zero rows" AC4 promises.
- **Reproduction:** `SELECT ''::uuid` and `SELECT 'not-a-uuid'::uuid` both raise `invalid input syntax for
  type uuid`; the live `labor_rules` policy uses the `NULLIF` form (empty handled, non-uuid still throws).
- **Specification (write first):** tests that (a) an unset and an empty `app.tenant_id` both yield zero rows
  (never an error), and (b) a non-UUID `app.tenant_id` yields zero rows (or a typed, caught error), never a
  raw cast 500.
- **Proposed fix:** correct AC2 to mandate the `NULLIF` form; make the policy tolerate a malformed value
  (e.g. a `SECURITY DEFINER` helper that returns NULL on bad input, or validate/normalize `app.tenant_id`
  in the session-context middleware before any statement runs).
- **Risk if unfixed:** the published AC is wrong (fails AC4 if built literally), and a malformed tenant
  context DoSes the tenant with 500s instead of failing closed.

### BUG-023 — F60: "every domain table gets `tenant_id`" is over-broad for global reference tables
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P3 · **Size:** XS · **Pattern:** D5
- **Status:** ✅ Fixed (migration `0056_bug023_global_reference_policy`) · **Type:** Defect (spec over-generalization) · relates to [[BUG-009]]
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.25d (est.)
- **Description:** F60.AC1 says **every** domain table gets `tenant_id UUID NOT NULL`. But global reference
  tables are correctly tenant-less: `weather_codes` has no `tenant_id` and only `SELECT` for `app_rw`
  (verified). Applying `tenant_id` to shared reference data would be wrong (it is the same for all tenants),
  and the story never states the **write** policy for global tables (which tenant, if any, may mutate them).
- **Specification (write first):** a documented list of global/reference tables that are exempt from
  `tenant_id`, plus a test that `app_rw` cannot write them (read-only) and the ETL/global-admin owns their
  writes (ties to the BUG-009 per-tenant-prune guard).
- **Proposed fix:** carve out a named set of global reference tables in F60.AC1; state their grant/write
  policy explicitly.
- **Acceptance criteria:**
  - **AC1** — The F60/schema contract names every global table by category and states whether it has RLS, which application roles may read it, and which controlled path may write it. For the current schema: `weather_codes` is the sole F47 shared reference table (`app_rw`/`app_ro` SELECT only; migration/ETL owner writes); `tenants` is the self-RLS-protected global root; `labor_rule_templates` is a global policy registry inaccessible directly to application roles and read by the security-definer onboarding function. `employee_pii` remains tenant-scoped.
  - **AC2** — Every F47 tenant-owned domain table retains `tenant_id NOT NULL` and RLS; the named global reference set is disjoint from that domain-table set.
  - **AC3** — PostgreSQL reports SELECT but no INSERT, UPDATE, DELETE, or TRUNCATE privilege on `weather_codes` for `app_rw` and `app_ro`; neither application role has direct privileges on `labor_rule_templates`; `tenants` grants remain SELECT-only and its existing self-scoping RLS remains enabled.
  - **AC4** — Tenant-scoped ETL prune operations never delete rows from any named global reference table; full snapshot and incremental weather loads remain upsert-only for `weather_codes`.
  - **AC5** — A catalog-driven regression detects a newly added F47 tenant-owned table without `tenant_id`/RLS, an unnamed global reference table, or privilege drift on the named global tables.
- **Edge / adversarial cases:** application DML including TRUNCATE is denied even when a tenant context is set; missing tenant context does not change global-reference write grants; a second tenant snapshot missing a known weather code cannot prune it; a future table with no `tenant_id` fails the classification check unless it is explicitly registered under an approved global category; the database owner/ETL path retains its existing ability to perform controlled upserts.
- **Cross-references:** F60.ac1/ac5; `docs/schema.md` §1.1/§1.5/§3.1a; `docs/architecture/saas-multi-tenancy.md` §2.2; migration `0001`; BUG-009; `scripts/etl_excel_to_postgres.py::tables_to_prune`.
- **Expected outcome:** Global reference data has an explicit, least-privilege write policy and cannot be mutated or pruned by tenant application paths.
- **Resolution:** `docs/schema.md` and `docs/architecture/saas-multi-tenancy.md` now distinguish the tenant root, shared reference data, and global policy registry, including RLS, reader, and writer policy. Migration `0056` normalizes `tenants` and `weather_codes` to SELECT-only for `app_rw`/`app_ro`, and removes direct app-role access to `labor_rule_templates`. The integration test checks effective ACLs and denied DML/TRUNCATE; catalog tests protect the named table categories and the tenant ETL prune boundary. Verified on disposable PostgreSQL 16 with the BUG-023 tests, existing tenant RLS tests, and migration round-trip.
- **Risk if unfixed:** a literal implementation adds spurious `tenant_id` to reference data, or leaves
  global-table writes ungoverned.

### BUG-024 — F60: scale-safe migration gotchas (CONCURRENTLY on partitioned parents; backfill write window)
- **Feature:** [F60](./FEATURES.md) (CS-060a) · **Priority:** P2 · **Size:** S · **Pattern:** D5
- **Status:** ✅ Fixed (2026-11-28) — `db/partition_migrations.py` helpers: parent index via `CREATE INDEX ON ONLY` + per-partition `CREATE INDEX CONCURRENTLY` + `ATTACH PARTITION`; backfill stamps the cutover tenant via `SET DEFAULT` + a `NOT VALID` NOT-NULL check (no NULL-tenant write window) then `VALIDATE` + `SET NOT NULL` + drop the temporary guards. Recipe corrected in `docs/architecture/saas-multi-tenancy.md` + `PLAN.md`. Test: `test_bug024_partition_migrations.py` (2 — index attach + concurrent-insert-during-backfill gets the tenant, never NULL). Codex dev / Claude validate.
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** CS-060a's "scale-safe" recipe has two flaws for the partitioned tables (`transactions`,
  `weather_hourly`, `rule_eval_log`):
  1. **`CREATE INDEX CONCURRENTLY` is not supported on a partitioned parent** — Postgres rejects it; you must
     create the index on each partition and `ATTACH`, or create it on the parent `ONLY` and build children
     concurrently. The blanket recipe fails on exactly the big tables it targets.
  2. **Backfill write window:** between `ADD COLUMN tenant_id` (nullable) and `VALIDATE … NOT NULL`,
     concurrent INSERTs (the story deploys app code "alongside") can land `NULL tenant_id`, which is then
     invisible under RLS and blocks `VALIDATE`. No DEFAULT/trigger covers the window.
- **Specification (write first):** a migration test on a partitioned table proving the index path works and
  that no row can acquire a `NULL tenant_id` during the window.
- **Proposed fix:** per-partition `CREATE INDEX CONCURRENTLY` + `ATTACH` (or parent `ONLY` + children); set a
  temporary `DEFAULT`/`BEFORE INSERT` trigger that stamps the cutover tenant during the backfill window, then
  `VALIDATE` and drop the default.
- **Risk if unfixed:** the migration errors out mid-flight on big tables, or silently orphans concurrently
  written rows with `NULL tenant_id`.

### BUG-025 — F60: per-request tenant context is lost on an autocommit connection; role not pinned under pooling
- **Feature:** [F60](./FEATURES.md) (CS-060c) · **Priority:** P2 · **Size:** XS · **Pattern:** D2
- **Status:** ✅ Fixed (verified 2026-11-21) — `data_access/session.py::open_session_context` **refuses an autocommit connection** (`SessionContextError`), and issues transaction-local `SET LOCAL ROLE <role>` + parameterized `set_config('app.tenant_id', …, true)` together inside an explicit transaction; the non-local `SET ROLE` leak is closed with [[BUG-013]] (`compliance/engine.py`, `rules_admin.py` now use `SET LOCAL ROLE`). Autocommit refusal is covered by `test_data_access.py` F45.ac7; the **transaction-locality / no-leak-across-pooled-clients** property is now guarded by `test_bug025_pooling_session.py` (role and tenant GUC both reset at commit; verified end-to-end through PgBouncer 6432). · relates to [[BUG-013]], [[BUG-017]]
- **Developer:** Unassigned · **Found:** 2026-11-14 · **Duration:** ~0.5d (est.)
- **Description:** CS-060c sets tenant context with `SET LOCAL app.tenant_id`, which only persists inside an
  explicit transaction. On an **autocommit** connection the setting evaporates before the next statement →
  every query returns zero rows with no error (silent empty results), and nothing in the story requires the
  middleware to assert `not autocommit`. Separately, CS-060c pins the tenant GUC but says nothing about the
  **role**; the data-plane services use non-local `SET ROLE` (BUG-013), which leaks across pooled backends —
  CS-060c should mandate `SET LOCAL ROLE app_rw` alongside the tenant GUC for pooling safety.
- **Specification (write first):** tests that the middleware refuses (typed error) an autocommit connection,
  and that both the role and the tenant GUC are transaction-local (do not leak to the next pooled client).
- **Proposed fix:** the session-context middleware opens an explicit transaction, asserts `not autocommit`,
  and issues `SET LOCAL ROLE app_rw` + `SET LOCAL app.tenant_id = …` together before the first statement.
- **Risk if unfixed:** silent empty results under a misconfigured pool, and role state bleeding across
  tenants' pooled connections.

### BUG-026 — F60: `langgraph_checkpoints` still throws on a malformed tenant context (BUG-022 fix incomplete)
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P2 · **Size:** S · **Pattern:** D5/D2 · relates to [[BUG-022]]
- **Status:** ✅ Fixed (migration `0009` — a **catalog-driven sweep** recreates every `tenant_isolation` policy still on the inline form to `app_current_tenant()`; on the current schema that is `langgraph_checkpoints`, and the sweep is self-correcting for any future drift. Verified: malformed context on `langgraph_checkpoints` now yields 0 rows, 0 inline-form policies remain. Tests: `test_langgraph_checkpoints_fail_closed_on_malformed` + the BUG-027 gate assertion) · **Type:** Defect (incomplete fix — hand-maintained table list drifted) · **Found:** 2026-11-15
- **Developer:** Unassigned · **Duration:** ~0.5d (est.)
- **Description:** Migration `0006` (BUG-022) swaps every `tenant_isolation` policy to the fail-closed
  `tenant_id = app_current_tenant()` form, but its `TENANT_TABLES` list was copied from `0001` and does **not**
  include `langgraph_checkpoints` (created later, in `0003`). That table's policy is therefore still the old
  throwing inline form `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid`. Fail-closed is
  now **inconsistent across tables**: a malformed/non-UUID `app.tenant_id` yields 0 rows everywhere BUT the
  LangGraph checkpoint store, where it 500s — the exact BUG-022 failure, on the agent's own checkpoint reads.
- **Reproduction (verified 2026-11-15):** `SET LOCAL ROLE app_rw; SELECT set_config('app.tenant_id','not-a-uuid',true);
  SELECT count(*) FROM langgraph_checkpoints;` → `ERROR: invalid input syntax for type uuid: "not-a-uuid"`
  (whereas the same against `stores` returns 0 rows). `pg_policy` shows `langgraph_checkpoints` using the
  inline `NULLIF(...)::uuid` form while every other table uses `app_current_tenant()`.
- **Specification (write first):** a test asserting EVERY `tenant_isolation` policy (every tenant-scoped base
  table + partition child) uses the fail-closed `app_current_tenant()` form, and that a malformed context on
  `langgraph_checkpoints` yields 0 rows, never a cast error.
- **Proposed fix:** migration `0008` swaps `langgraph_checkpoints` to `tenant_id = app_current_tenant()`; to
  prevent recurrence, **derive the swap set from the catalog** (every relation carrying a `tenant_isolation`
  policy) rather than a hand-maintained Python list, so no future table is silently missed. Closes with BUG-027.
- **Risk if unfixed:** a hostile or buggy token can DoS the agent's checkpoint store with 500s instead of
  failing closed, and the "every table is fail-closed" guarantee (F60.AC2) is false.

### BUG-027 — F68: isolation gate asserts FORCE but not the fail-closed policy EXPRESSION
- **Feature:** [F68](./FEATURES.md) (CS-068a) · **Priority:** P2 · **Size:** XS · **Pattern:** D3 · relates to [[BUG-026]]
- **Status:** ✅ Fixed (isolation gate now asserts the policy **expression**: `test_every_tenant_policy_is_fail_closed` checks every `tenant_isolation`/`tenant_self_isolation` policy's USING **and** WITH CHECK reference `app_current_tenant` — would have gone red on BUG-026) · **Type:** Defect (test coverage gap — let BUG-026 through) · **Found:** 2026-11-15
- **Developer:** Unassigned · **Duration:** ~0.25d (est.)
- **Description:** `test/test_isolation_gate.py` asserts `relforcerowsecurity` on every tenant table and
  partition, but never asserts the policy *qual* is the fail-closed `app_current_tenant()` form. That is why
  BUG-026 (a table left on the throwing inline form) passed the gate green. FORCE can be correct while the
  policy still 500s on malformed input.
- **Reproduction:** `langgraph_checkpoints` has FORCE RLS and is in the gate's allow-list, yet 500s on a
  non-UUID context (BUG-026) — the gate stays green.
- **Specification (write first):** extend the coverage meta-test to assert `pg_get_expr(polqual, polrelid)`
  references `app_current_tenant` for every `tenant_isolation` policy (base tables + partition children).
- **Proposed fix:** add the policy-expression assertion to `CoverageGate`; it then fails until BUG-026 lands.
- **Risk if unfixed:** a future migration can revert any table to the throwing/`USING(true)` form while the
  gate stays green — the gate does not actually verify the isolation *rule*, only that RLS is forced.

### BUG-028 — F68: gate coverage test is brittle against future (non-default) partitions
- **Feature:** [F68](./FEATURES.md) (CS-068a) · **Priority:** P3 · **Size:** XS · **Pattern:** D9
- **Status:** ✅ Fixed (gate coverage test now excludes partition children structurally via `pg_inherits`, not a name pattern; regression test `test_future_partition_does_not_break_coverage` proves a 2099 period partition is not flagged) · **Type:** Defect (test brittleness — false failure on a legitimate schema change) · **Found:** 2026-11-15
- **Developer:** Unassigned · **Duration:** ~0.25d (est.)
- **Description:** `test_every_tenant_id_table_is_covered_and_forced` excludes partition children by **name**
  (`table_name NOT LIKE '%_default'`). Partition children inherit the `tenant_id` column, so a future period
  partition (e.g. `transactions_2026_01`) would appear in the scan, not match `%_default`, not be in the
  allow-list, and **fail the gate on a legitimate ops partition add**.
- **Reproduction (verified 2026-11-15):** the `*_default` children already appear in
  `information_schema.columns` with a `tenant_id` column; only the `%_default` name filter hides them. A
  non-default child name would slip past the filter and trip the allow-list assertion.
- **Specification (write first):** the coverage test excludes partition children **structurally** (via
  `pg_inherits` / `pg_partitioned_table`), not by name, and partition children are instead verified by the
  partition-RLS assertion (BUG-021 coverage).
- **Proposed fix:** replace the `NOT LIKE '%_default'` filter with "not a partition child" via `pg_inherits`.
- **Risk if unfixed:** the P0 isolation gate blocks merges whenever ops adds a time-range partition — a
  self-inflicted CI outage that pressures teams to weaken the gate.

### BUG-029 — F68: pooled context-bleed is proven only at the `SET LOCAL` level, not through PgBouncer
- **Feature:** [F68](./FEATURES.md) (CS-068a, ties CS-068b) · **Priority:** P3 · **Size:** S · **Pattern:** D3
- **Status:** ✅ Fixed (`test/test_pool_isolation.py` runs through PgBouncer transaction mode on 6432 with prepared statements disabled; two behavioural tests prove context does not survive across pooled transactions and two concurrent clients never see each other's rows; a `pool_mode=transaction` guard skips gracefully if the admin db is locked down) · **Type:** Gap (uncovered integration edge) · **Found:** 2026-11-15
- **Developer:** Unassigned · **Duration:** ~1d (est.)
- **Description:** The gate's `ContextBleed` test reuses a single psycopg connection across two transactions
  and proves `SET LOCAL` transaction-locality (the underlying mechanism). It does **not** exercise the real
  hazard F68.AC3 names: PgBouncer in transaction mode handing one physical backend to two different logical
  clients. The mechanism is proven; the end-to-end pooled path is not.
- **Specification (write first):** an integration test that routes two tenants' sessions through PgBouncer
  (port 6432, transaction mode) over the same pool and asserts tenant A's role/GUC never reaches tenant B's
  reuse of the physical connection.
- **Proposed fix:** add a PgBouncer-in-the-loop integration test (fits CS-068b's suite); keep the existing
  unit-level `SET LOCAL` assertion as the fast first line.
- **Risk if unfixed:** a pooling misconfiguration (e.g. session vs transaction mode, or a non-local `SET
  ROLE`) that leaks context across tenants would pass the current gate.

### BUG-030 — F60: `app_current_tenant()` has no pinned `search_path`
- **Feature:** [F60](./FEATURES.md) (CS-060) · **Priority:** P3 · **Size:** XS · **Pattern:** D5
- **Status:** ✅ Fixed (migration `0008` recreates `app_current_tenant()` with `SET search_path = pg_catalog`; verified by `test_app_current_tenant_pins_search_path` — `proconfig` = `{search_path=pg_catalog}` — with the BUG-022 fail-closed tests still green) · **Type:** Hardening (defense-in-depth) · **Found:** 2026-11-15
- **Developer:** Unassigned · **Duration:** ~0.25d (est.)
- **Description:** The fail-closed helper `app_current_tenant()` (migration `0006`) is `STABLE` and runs as
  invoker (not `SECURITY DEFINER`), so a hijacked `search_path` is not a privilege-escalation today. But it
  references only built-ins; pinning `SET search_path = pg_catalog` is standard hardening and future-proofs it
  if the body ever grows or the function is later marked `SECURITY DEFINER`.
- **Specification (write first):** a test asserting `app_current_tenant()` has a pinned `search_path`
  (`proconfig` contains `search_path=pg_catalog`).
- **Proposed fix:** `ALTER FUNCTION app_current_tenant() SET search_path = pg_catalog` (or include it in the
  `CREATE FUNCTION` in a follow-up migration).
- **Risk if unfixed:** low today; becomes a real injection/escalation surface if the function is ever made
  `SECURITY DEFINER` or its body is extended, with no guard in place.

### BUG-031 — F30: API gateway connection pool is never closed (unclean shutdown)
- **Feature:** [F30](./FEATURES.md) (CS-030) · **Priority:** P2 · **Size:** XS · **Pattern:** D7
- **Status:** ✅ Done (2026-11-26) · **Type:** Defect (resource lifecycle) · **Found:** 2026-11-16
- **Developer:** Codex · **Duration:** ~0.25d
- **Description:** `api/db.py` creates a module-level `psycopg_pool.ConnectionPool` but never closes it. At
  interpreter shutdown its `__del__` tries to join the pool's worker thread, raising
  `PythonFinalizationError: cannot join thread at interpreter shutdown`. Under uvicorn the pool is also not
  drained on app shutdown, leaking server-side connections on reload/restart.
- **Reproduction (verified 2026-11-16):** running `test_api_foundation.py` prints
  `Exception ignored while calling deallocator <ConnectionPool.__del__>: PythonFinalizationError` after the
  suite passes.
- **Specification:** F30.ac1–ac2 cover lazy pool startup/liveness and pool ownership through app shutdown.
- **Resolution:** FastAPI lifespan closes `api.db.pool` in `finally` only when production DB accessors are
  selected. Pool opening remains lazy, `/healthz` stays database-independent, and injected adapters never
  close the shared production pool. `TestClient` lifecycle now closes the pool in the database-backed gateway
  test as well.
- **Verification:** `test_bug031_pool_lifecycle.py` 3/3; full non-migration suite 484 passed / 80 skipped;
  ruff and feature/spec traceability gates pass. The legacy API foundation integration remains environment-
  gated on a reachable gateway database and is included in the 80 skips in this run.
- **Risk if unfixed:** leaked PgBouncer/Postgres connections across restarts; noisy finalizer errors mask real
  shutdown problems.

### BUG-032 — F30: Next middleware is deprecated in Next 16 and gates only `/dashboard`
- **Feature:** [F30](./FEATURES.md) (CS-030) · **Priority:** P3 · **Size:** XS · **Pattern:** D9
- **Status:** ✅ Fixed (2026-11-28) — `coffee_shop/middleware.ts` → `proxy.ts` (Next 16 convention; no deprecation warning; CS-070 Host forwarding preserved); matcher broadened to gate all `(manager)` routes (dashboard + schedule + future), excluding `/login`, `/session-refresh`, `/api`, `/auth`, Next internals. Redirect decision factored into pure `app/auth-route.ts`; `test/auth-route.test.mts` asserts every authenticated route 307→`/login` and public paths pass. `npm run build` clean. Codex dev / Claude validate. · **Type:** Defect (deprecation + narrow matcher) · **Found:** 2026-11-16
- **Developer:** Unassigned · **Duration:** ~0.25d (est.)
- **Description:** `coffee_shop/middleware.ts` triggers Next 16's `middleware-to-proxy` deprecation warning
  (middleware is renamed to `proxy.ts`), and its `config.matcher` covers only `/dashboard/:path*`. When more
  `(manager)` routes land (CS-031–035), they won't be presence-gated by middleware — they'd rely solely on the
  layout's `/me` 401-redirect (defense-in-depth exists, but the first-line gate wouldn't fire).
- **Specification (write first):** a test/check that every authenticated route redirects an unauthenticated
  request to `/login` (not just `/dashboard`).
- **Proposed fix:** migrate to `proxy.ts` (the codemod), and broaden the matcher to all authenticated routes
  while excluding `/login`, `/api`, and Next internals.
- **Risk if unfixed:** a future deprecation removal breaks the gate; new manager routes ship without the
  first-line auth redirect.

### BUG-033 — F30: demo manager password falls back to a known default when env is unset
- **Feature:** [F30](./FEATURES.md) (CS-030) · **Priority:** P2 · **Size:** XS · **Pattern:** D2
- **Status:** ✅ Done (2026-11-24; superseded by CS-061a / BUG-035) · **Type:** Defect (insecure default; retired auth path) · **Found:** 2026-11-16
- **Developer:** Codex · **Duration:** ~0.5d
- **Description:** `api/config.py` hashes a hard-coded default password (`demo-pass-change-me`) when neither
  `DEMO_MANAGER_PASSWORD_HASH` nor `DEMO_MANAGER_PASSWORD` is set, so the demo runs out of the box. A
  deployment that forgets to set them ships a **publicly known** manager credential.
- **Specification (write first):** a test asserting that in prod mode (`COOKIE_SECURE=true`) startup **fails
  closed** unless a password hash is explicitly provided.
- **Proposed fix:** require `DEMO_MANAGER_PASSWORD_HASH` (raise at startup) whenever `COOKIE_SECURE=true` /
  non-dev; keep the convenience default for local dev only, behind a loud log warning. (Superseded once CS-061
  provides real `tenant_users` auth.)
- **Resolution:** CS-061a replaced and removed the production CS-030 demo login. The production `/auth/login`
  route is owned by `auth.api` and uses the tenant-auth service; legacy `DEMO_MANAGER_*` values are optional
  dormant-helper configuration only. `api.config` contains neither a known default password nor a generated
  password hash. Closeout plan: [BUG-033 demo auth closeout](./docs/plans/BUG-033-demo-auth-closeout.md).
- **Verification:** `test_bug033_demo_auth_closeout.py` (3 tests), `test_cs061a_gateway_integration.py` (13 tests),
  and `test_f61_auth_deployment_contract.py` (2 tests) all pass. Regressions cover no default secret, no legacy
  login route, and fail-closed CS-061a startup despite legacy credential variables.
- **Risk if unfixed:** a known-password manager login reachable in any non-local deployment.

### BUG-034 — F30: API gateway has no CORS/exposure policy (must stay internal)
- **Feature:** [F30](./FEATURES.md) (CS-030) · **Priority:** P3 · **Size:** XS · **Pattern:** D5 · relates to [[CS-070]]
- **Status:** ✅ Fixed (2026-11-28) — deny-by-default `CORSMiddleware` (empty allowlist from `GATEWAY_CORS_ALLOWED_ORIGINS`, rejects `*`/`null`), internal-only binding documented in `api/README.md` + `.env.example`, F30 AC3 added; public-edge CORS stays CS-070. Tests: 4 CORS regressions in `test_api_foundation.py`. Codex dev / Claude validate. · **Type:** Gap (deployment/security boundary) · **Found:** 2026-11-16
- **Description:** The gateway sets the `session` cookie and is reachable directly on its port. The design is
  **same-origin only** (browser → Next → rewrite → gateway), so the gateway must never be internet-exposed; it
  currently has no CORS policy and no binding guidance, so a misconfigured deployment could expose it directly
  (where a cross-origin page could drive `/auth/login` against it).
- **Specification (write first):** document that the gateway binds to localhost/internal only and is reached
  solely via the Next rewrite; optionally a deny-by-default CORS config asserted by a test.
- **Proposed fix:** bind the gateway to an internal interface; document the "never public" rule in
  `api/README.md`; fold the public edge (CORS locked to tenant origins) into CS-070's web-security work.
- **Risk if unfixed:** direct gateway exposure bypasses the same-origin assumptions behind the cookie/CSRF
  model.

### BUG-035 — F61/CS-030: production gateway still serves legacy demo auth at `/auth/login`
- **Feature:** [F61](./FEATURES.md) (CS-061a) / [F30](./FEATURES.md) (CS-030) · **Priority:** P0 · **Size:** M · **Pattern:** D1/D2
- **Status:** ✅ Resolved (CS-061a, 2026-11-16) · **Type:** Integration/security-boundary defect · **Found:** 2026-11-16
- **Developer:** Unassigned · **Duration:** ~3d (est.)
- **Root cause:** CS-061a supplies an unmounted `auth.api.create_auth_router(...)`, while the deployed
  `api.app` continues to declare `POST /auth/login` itself. That legacy handler authenticates only the
  `DEMO_MANAGER_*` configuration and emits the CS-030 HS256 `session` cookie; no startup wiring creates an
  `AUTH_DATABASE_URL` auth connection, constructs `TenantAuthService`, includes the RS256 router, or changes
  `current_claims`/`/stores` to consume reconciled CS-061a principals. Mounting both routers would also create
  an ambiguous duplicate `POST /auth/login` route, where Starlette selects the earlier legacy handler.
- **Reproduction (verified 2026-11-16):** inspect `api/app.py` and run
  `python3 -m unittest discover -s test -p 'test_f61*.py' -v`; all eight isolated CS-061a contracts pass,
  yet `api/app.py` imports only `.auth` and defines its own `/auth/login` with `issue_token`/
  `set_session_cookie`, with no `create_auth_router` or `include_router` reference. The existing
  `test_api_foundation.py` codifies that legacy JSON shape and `session` cookie, proving the two contracts
  cannot coexist on the same endpoint.
- **Impact:** integrating the candidate without an explicit gateway cutover leaves the reachable manager API
  on the legacy demo credential/session scheme rather than the CS-061a Argon2id, RS256, refresh-family, and
  browser-cookie boundary. A naive router mount can silently preserve the legacy route because of route order.
- **Acceptance criteria:**
  - Replace or version the legacy `/auth/login` endpoint; exactly one production handler owns each CS-061a
    auth route and it uses a `TenantAuthService` built from the dedicated auth principal.
  - Make gateway startup fail closed for missing/invalid auth DSN, JWT keyring, issuer/audience, or refresh
    pepper; never fall back to `SESSION_SECRET`/`DEMO_MANAGER_*` in production.
  - Authenticate protected gateway requests from validated, canonical CS-061a claims before opening the
    `app_rw` RLS transaction, and prove token tenant claims cannot be overridden by request input.
  - Add ASGI integration tests for duplicate-route absence, JSON/browser transport separation, malformed /
    multiple / missing bearer and cookie credentials, cross-tenant rejection, and a CS-030 migration or
    compatibility plan. Coordinate CS-070 for CSRF/CORS/routing policy rather than weakening the cookie
    attributes.
- **Risk if unfixed:** the application can report CS-061a’s unit contracts green while serving an older,
  incompatible authentication boundary to real gateway traffic.

### BUG-036 — F30/CS-070: manager UI remains wired to the retired `session` cookie after gateway cutover
- **Feature:** [F30](./FEATURES.md) (CS-030) / [F70](./FEATURES.md) (CS-070) · **Priority:** P0 · **Size:** M · **Pattern:** D1
- **Status:** ✅ Resolved (CS-061a, 2026-11-16) · **Type:** Compatibility regression / incomplete cutover · **Found:** 2026-11-16
- **Developer:** Unassigned · **Duration:** ~3d (est.)
- **Root cause:** the CS-061a gateway cutover removes the legacy HS256 `session` authentication route and
  accepts only an RS256 bearer access token or `access_token` cookie, but the checked-in Next manager app
  still posts to `/api/auth/login` expecting the old result and checks/sends only `session`. Specifically,
  `coffee_shop/middleware.ts`, `(manager)/layout.tsx`, and `(manager)/dashboard/page.tsx` call
  `request.cookies.has("session")` or forward `Cookie: session=…`; the gateway now returns no such cookie
  and rejects it on `/me` and `/stores`.
- **Reproduction (verified 2026-11-16):** `rg -n "session|/auth/login|/me" coffee_shop` shows the UI's
  session-only flow, while `python3 -m unittest discover -s test -p 'test_cs061a_gateway_integration.py' -v`
  passes and proves the gateway's sole `/auth/login` response is a CS-061a JSON token pair with no cookie.
  A browser completing the existing UI login therefore remains unauthenticated at the protected layout and
  is redirected/rejected rather than reaching the manager dashboard.
- **Impact:** the backend's secure CS-061a boundary is correct, but the shipped manager UI cannot use it;
  this turns the backend cutover into a user-visible login outage and leaves the documented CS-030
  compatibility claim unfulfilled.
- **Acceptance criteria:**
  - Change the UI login to the browser transport (`/api/auth/browser/login`) and verify it never reads either
    token from JavaScript; the browser must receive the `HttpOnly; Secure; SameSite=Strict` cookies through
    the same-origin rewrite.
  - Replace all `session` checks/forwarding in middleware, manager layout, dashboard, and logout with the
    CS-061a `access_token` / browser refresh behavior; validate `/me` and `/stores` work after login and
    fail closed after logout or refresh replay.
  - Add browser/Next integration coverage for the cookie path and proxy/rewrite behavior, including expired
    access + browser refresh, absence of legacy `/auth/login` response assumptions, and no client-side token
    exposure. Coordinate CSRF/CORS and tenant routing policy with CS-070.
- **Risk if unfixed:** every manager login against the cut-over gateway fails to establish the UI's protected
  session, blocking the product despite green backend authentication tests.

### BUG-037 — F30/CS-070: manager UI never uses the CS-061a browser refresh credential
- **Feature:** [F30](./FEATURES.md) (CS-030) / [F70](./FEATURES.md) (CS-070) · **Priority:** P1 · **Size:** S · **Pattern:** D1
- **Status:** ✅ Resolved (CS-061a, 2026-11-16) · **Type:** Session continuity gap · **Found:** 2026-11-16
- **Developer:** Unassigned · **Duration:** ~1d (est.)
- **Root cause:** the BUG-036 migration changes login, middleware, and server components to use the
  short-lived `access_token`, and correctly proxies `/auth/browser/refresh`, but no UI/middleware/route
  handler ever calls that refresh endpoint. After the fixed 900-second access-token lifetime, middleware still
  sees the stale cookie, then `/me` or `/stores` returns 401 and the layout/dashboard redirects to `/login`.
  The 7-day HttpOnly `refresh_token` is therefore unused by the manager application.
- **Reproduction (verified 2026-11-16):** `rg -n "auth/browser/refresh|refresh_token" coffee_shop` finds
  only the Next rewrite/comment, while `layout.tsx` and `dashboard/page.tsx` redirect on a 401 with no refresh
  attempt. `test_cs061a_manager_ui_compat.py` proves the endpoint itself rotates and detects replay, but does
  not exercise an expired-access UI recovery path because none exists.
- **Impact:** managers are forced to re-enter credentials every 15 minutes despite holding a valid browser
  refresh credential, and the BUG-036 acceptance criterion for browser-refresh behavior is not met.
- **Acceptance criteria:**
  - Add a same-origin refresh flow that preserves `HttpOnly` secrecy, sends the refresh cookie only to
    `/auth/browser/refresh`, relays replacement `Set-Cookie` headers to the browser, and retries the failed
    authenticated UI request exactly once.
  - Expired/malformed/replayed refresh credentials must clear both cookies and redirect only to the fixed
    local `/login` route; no user-controlled return URL may be reflected into a redirect.
  - Add UI/browser integration tests for expired access recovery, refresh replay/failure, duplicate/stale
    cookie rejection, cookie path forwarding, and token non-exposure in rendered HTML, client state, logs, or
    cache keys. Coordinate CSRF/CORS behavior with CS-070.
- **Risk if unfixed:** a valid 7-day refresh session offers no user benefit, producing recurring authentication
  outages and encouraging an insecure client-side token workaround.

### BUG-038 — F61/CS-061b: auth hardening is bypassed over the production (pooled) repository
- **Feature:** [F61](./FEATURES.md) (CS-061b) · **Priority:** P0 · **Size:** M · **Pattern:** D2/D3
- **Status:** ✅ Resolved (CS-061b, 2026-11-16) · **Type:** Integration / security-boundary defect (fail-open) · **Found:** 2026-11-16 (candidate validation)
- **Developer:** Unassigned (Codex to fix) · **Duration:** ~1d (est.)
- **Root cause:** `TenantAuthService` routes **every** CS-061b behaviour through concrete-class checks
  `isinstance(self._repo, DatabaseAuthRepository)` / `isinstance(self._repo, InMemoryAuthRepository)`
  (`coffee-scheduler/auth/service.py` — `authorize_access_request`, `login_json`, `revoke_user_sessions`,
  `request_password_reset`, `redeem_password_reset`, `begin/confirm_mfa_enrollment`). The production gateway
  (`api/auth_gateway.build_auth_service_from_env`) wires `PooledAuthRepository`, which subclasses
  `AuthRepository` — **not** `DatabaseAuthRepository` — and does not implement the CS-061b repository methods
  (`access_state`, `revoke_user_sessions`, `record_login_attempt`, `login_locked`, `get_mfa`, `store_mfa`,
  `issue/consume_password_reset`, …). So over the real production repo every DB branch is skipped and the
  service silently falls back to in-process memory. Concretely, in production:
  - **Tenant suspension is never enforced.** `authorize_access_request` first checks the constructor-frozen
    `self._tenant_status` (always `"active"`; nothing updates it from `tenants.status`) and, because the repo
    is not a `DatabaseAuthRepository`, never calls the owner-run `auth_access_state` function. A suspended /
    churned / trial tenant's unexpired access tokens keep authorizing `/stores` and `/me` → **403 is never
    returned** (F61.AC3.4 / AC3.6 fail open). *(User **deactivation** is still caught, via the CS-061a
    `get_tenant_user_by_id` reconciliation in `authenticate_access_token`; tenant status is the gap.)*
  - **Password-reset redeem crashes and never persists.** `redeem_password_reset` takes the in-memory branch
    and dereferences `self._repo._users`, which `PooledAuthRepository` does not have →
    `AttributeError: 'PooledAuthRepository' object has no attribute '_users'`. The DB password is never
    updated and no session is invalidated (F61.AC4.7–4.9).
  - **Revocation / throttle / MFA are process-local, not durable or shared.** `revoke_user_sessions` matches
    neither isinstance branch, so it never calls `auth_revoke_user_sessions` — refresh families are not
    revoked in the DB and the cutoff lives only in one process's dict; login throttle uses the in-process
    `LoginRateLimiter` and MFA uses the in-process `self._mfa` dict, so the migration-0011 tables
    (`auth_login_attempts`, `auth_mfa_recovery_codes`, `auth_revoked_tokens`) and their functions are **dead
    in production**. A load balancer sending the next request to another instance — or any process restart —
    resets lockout, drops revocations, and loses MFA state (F61.AC3.5, AC4.10–4.13).
- **Reproduction (verified 2026-11-16 against a disposable PostgreSQL 16, migrations `0001..0011` applied):**
  - `coffee-scheduler/test/test_cs061b_production_repo_path.py` (no DB) — three RED assertions: over a
    minimal non-fixture `AuthRepository` that reports its tenant suspended, `authorize_access_request` does
    **not** raise `TenantSuspendedError` and never calls `access_state`; `redeem_password_reset` raises the
    `self._repo._users` `AttributeError`.
  - `coffee-scheduler/test/test_cs061b_service_integration.py` (opt-in `CS061B_DATABASE_INTEGRATION=1`) — the
    **five** service-over-`DatabaseAuthRepository` proofs PASS (suspension, durable session revocation, reset
    consume + session invalidation, throttle lockout, MFA enrol/require/replay — each across a fresh auth_svc
    connection), while `test_production_pooled_repository_enforces_suspension` (service over the real
    `PooledAuthRepository`, tenant suspended after login) FAILS: `TenantSuspendedError not raised`.
  - Direct probe (same DB): `isinstance(PooledAuthRepository(pool), DatabaseAuthRepository) == False`;
    `DatabaseAuthRepository` → `TenantSuspendedError` (correct), `PooledAuthRepository` → authorize returns a
    valid `Principal` for the suspended tenant.
- **Impact:** the migration, the `auth_*` functions, `DatabaseAuthRepository`, and the Codex
  `test_cs061b_database_integration.py` repository-level proof are all correct, but the **reachable gateway**
  never exercises them. Integrating the candidate as-is ships an auth boundary where tenant suspension does
  not take effect, password reset 500s, and revocation/lockout/MFA are per-process — i.e. the CS-061b
  acceptance criteria are not met where it counts, despite a green in-memory contract suite.
- **Acceptance criteria (for the fix):**
  - Drive all CS-061b behaviour through the `AuthRepository` interface, not concrete-class `isinstance`
    checks: declare the CS-061b operations (`access_state`, `revoke_user_sessions`, `record_login_attempt`,
    `login_locked`, `issue/consume_password_reset`, `store/get/consume` MFA) on `AuthRepository` and implement
    them on **both** `InMemoryAuthRepository` and `PooledAuthRepository` (which must delegate to its per-call
    `DatabaseAuthRepository`, as it already does for the CS-061a methods).
  - Enforce tenant `status` per request from the database of record (or an equivalent durable source) rather
    than the constructor-frozen `self._tenant_status`, so a suspended tenant is refused on the next protected
    request through the pooled repo.
  - Back revocation list, session cutoffs, login throttle/lockout, and MFA with the migration-0011 tables in
    production so they are durable and shared across instances; `redeem_password_reset` must persist through
    `auth_consume_password_reset` and never touch an in-memory `_users`.
  - Keep the existing authoritative contracts and the CS-061a suite green; turn
    `test_cs061b_production_repo_path.py` and the pooled case in `test_cs061b_service_integration.py` green
    **without** weakening either test.
- **Secondary findings (same fix pass, lower severity, do not block on their own):**
  - **No IP-scoped throttle.** `LoginAttemptKey.account()` ignores `ip`, and `auth_record_login_attempt` /
    `auth_login_locked` count only by `(tenant_id, email)`; the recorded `ip`/`inet` column is never used, so
    the independent IP throttle / credential-stuffing defence in F61.AC4 is absent (the account lockout and
    "no cross-tenant DoS" invariant do hold). Add a bounded IP-scoped limiter or document the deferral.
  - **Config constants ignored.** `.env.example` advertises `AUTH_LOGIN_MAX_FAILURES`,
    `AUTH_LOGIN_LOCKOUT_SECONDS`, `AUTH_PASSWORD_RESET_TTL_SECONDS`, but `auth/ratelimit.py` hard-codes `5` /
    `900`, the SQL hard-codes `>= 5` / `15 minutes`, and `auth/reset.py` hard-codes `3600`. Read them or drop
    the env keys.
  - **Bespoke MFA cipher.** `MfaSecretCipher` is an unauthenticated, hand-rolled repeating-keystream XOR
    (`SHA256(key‖nonce)`); it encrypts-at-rest and round-trips but is not a vetted AEAD for a payroll-adjacent
    TOTP seed. Consider AES-GCM / Fernet. (Contract only required "encrypted at rest"; flagged as hardening.)
- **Risk if unfixed:** a suspended / non-paying / compromised tenant retains full API access until every
  access token naturally expires and across refreshes; password reset is a hard 500; and account lockout and
  MFA are trivially defeated by a restart or a second instance — the application reports CS-061b green while
  serving a fail-open auth boundary to real gateway traffic.

### BUG-039 — F61/CS-061b: an undecryptable MFA secret crashes login (500) instead of the opaque auth failure
- **Feature:** [F61](./FEATURES.md) (CS-061b) · **Priority:** P2 · **Size:** S · **Pattern:** D2
- **Status:** ✅ Resolved (CS-061b, 2026-11-16) · **Type:** Fail-closed-robustness / security-invariant deviation · **Found:** 2026-11-16 (Claude final independent validation of candidate `2dabcfa`)
- **Developer:** Unassigned · **Duration:** ~0.5d (est.)
- **Root cause:** In `TenantAuthService.login_json` (`coffee-scheduler/auth/service.py`, the MFA block ~L144–155)
  the `try` wrapping the decrypt-and-consume step catches **only** `MfaReplayError`:
  `secret = self._mfa_cipher.decrypt(state['ciphertext']).decode()` runs inside it, but
  `MfaSecretCipher.decrypt` raises `ValueError('invalid MFA ciphertext')` (and `.decode()` can raise
  `UnicodeDecodeError`) whenever the stored `mfa_secret_ciphertext` cannot be authenticated/decrypted. That
  `ValueError` is **not** caught, so it propagates out of the auth service and surfaces to the gateway as an
  uncaught exception (HTTP 500), not the generic `AuthenticationError`.
- **Why it matters (contract):** the CS-061b SDD (`docs/sdd-cs061b.md`, "Security invariants and edge cases")
  requires **"Fail-closed everywhere … a missing/short pepper or MFA key is a refusal or a hard configuration
  error — never an open default"** and **"One opaque failure … refusals that reach a client must be
  externally indistinguishable from an ordinary credential failure — no message, no status … that reveals …
  MFA-enabled state"**. A per-request `ValueError`/500 is neither a clean refusal nor a startup config error,
  and the 500-vs-401 difference is an oracle that distinguishes an MFA-enabled account whose secret is
  undecryptable from an ordinary bad-credential 401. (No token is issued, so there is **no authentication
  bypass** — the failure is closed in the security sense; the defect is the *form* of the failure.)
- **Reachable through ordinary operations:** rotating `AUTH_MFA_ENC_KEY` (the key is global; stored secrets
  are per-user) makes **every** existing MFA secret undecryptable → every MFA owner/manager login 500s until
  re-enrolment — an availability incident, not a graceful failure. Also triggered by at-rest corruption or a
  DB-write tamper of the column.
- **Reproduction (verified 2026-11-16):**
  - `coffee-scheduler/test/test_f61_mfa_cipher_failclosed_contract.py` (no DB, in-memory contract fixture) —
    two RED assertions: after a simulated `AUTH_MFA_ENC_KEY` rotation, and after corrupting the stored
    ciphertext in place, `login_json` raises `ValueError('invalid MFA ciphertext')` where
    `AuthenticationError` is required.
  - Live pooled-repo probe over disposable PostgreSQL (migrations `0001..0011`, `CS061B_DATABASE_INTEGRATION=1`):
    enrol MFA, then `UPDATE tenant_users SET mfa_secret_ciphertext = '\xdeadbeef' WHERE id=…`; the next MFA
    login over the production `PooledAuthRepository` raises an uncaught `ValueError`, not `AuthenticationError`.
    (All other pooled-path hardening checks — suspension, deactivation, session cutoff, jti revocation, durable
    reset + session invalidation, durable throttle lockout, MFA enrol/require/replay/recovery, cross-tenant
    isolation — passed.)
- **Acceptance criteria (for the fix):**
  - A stored MFA secret that cannot be decrypted (key rotation, corruption, tamper) makes `login_json` /
    `login_browser` raise the generic `AuthenticationError` (opaque credential failure), issuing no tokens and
    returning the same status/shape/timing as an ordinary bad password — no uncaught `ValueError`, no 500, no
    MFA-state oracle. Widen the MFA block to map decrypt/`decode` failures to the opaque failure (while still
    treating a legitimately missing cipher config as the documented hard configuration error).
  - Add the failing-first regression above and keep every existing CS-061a/CS-061b contract and the live DB
    integration suite green; do not weaken any negative case.
- **Related (pre-existing, re-confirmed this pass — not introduced by this candidate; see BUG-038 "Secondary
  findings"):** the independent **IP-scoped login throttle is still absent** (`LoginAttemptKey.account()`
  ignores `ip`; `auth_record_login_attempt`/`auth_login_locked` count only by `(tenant_id, email)` — verified
  live: 10 failures from one IP across distinct emails do not throttle a fresh account from that IP), contrary
  to SDD AC4.10's "independently, on the client IP"; and the **login/reset config tunables are ignored**
  (`.env.example` advertises `AUTH_LOGIN_MAX_FAILURES`/`AUTH_LOGIN_LOCKOUT_SECONDS`/`AUTH_PASSWORD_RESET_TTL_SECONDS`
  but `auth/ratelimit.py` hard-codes `5`/`900`, migration `0011` hard-codes `>= 5`/`15 minutes`, and
  `auth/reset.py` hard-codes `3600`). Also **code-slop:** `TenantAuthService.from_environment`
  (`auth/service.py`) is dead (no caller; the gateway uses `build_auth_service_from_env`) and is itself broken
  — it never `return`s the service it builds and references `DatabaseAuthRepository`, which `service.py` does
  not import (a `NameError` if ever called). These do not block on their own but should be closed with the fix.
- **Risk if unfixed:** a routine encryption-key rotation turns into a 500 outage for every MFA-protected
  owner/manager, and the MFA-path status difference gives an account-state oracle the SDD explicitly forbids.

### BUG-040 — F61/CS-061b: migration 0011 is not reversible — downgrade leaks its auth_* functions, breaking the F43.ac3 round-trip
- **Feature:** [F61](./FEATURES.md) (CS-061b) · also regresses [F43](./FEATURES.md).ac3 · **Priority:** P1 · **Size:** S · **Pattern:** D4
- **Status:** ✅ Resolved (CS-061b, 2026-11-16) · **Type:** Migration reversibility regression · **Found:** 2026-11-16 (Claude final independent validation of candidate `2dabcfa`)
- **Developer:** Unassigned · **Duration:** ~0.5d (est.)
- **Root cause:** `db/migrations/versions/0011_cs061b_auth_hardening.py` `upgrade()` creates **11** `auth_*`
  `SECURITY DEFINER` functions with plain `CREATE FUNCTION` (not `CREATE OR REPLACE`), but `downgrade()` only
  `DROP TABLE`s the four new tables and `DROP COLUMN`s the four `tenant_users` columns — it never
  `DROP FUNCTION`s `auth_access_state`, `auth_revoke_access_token`, `auth_revoke_user_sessions`,
  `auth_issue_password_reset`, `auth_consume_password_reset`, `auth_record_login_attempt`,
  `auth_login_locked`, `auth_store_mfa`, `auth_consume_mfa_step`, `auth_get_mfa`, or
  `auth_consume_recovery_code`. After a downgrade those functions survive, so the next `upgrade` aborts at
  `CREATE FUNCTION auth_access_state(...)` with `DuplicateFunction: function "auth_access_state" already
  exists with same argument types`. The CS-061a migration `0010` established the correct pattern — its
  `downgrade()` runs `DROP FUNCTION IF EXISTS` for every function it created — which `0011` does not follow.
- **Reproduction (verified 2026-11-16 on pristine, single-database PostgreSQL 16 clusters — role-clean):**
  - `coffee-scheduler/test/test_migrations_roundtrip.py::...::test_upgrade_downgrade_upgrade_leaves_only_alembic_metadata_at_base`
    (the existing F43.ac3 reversibility gate; runs only when `DATABASE_URL` is set): **PASSES at base
    `f78dc7a` (no 0011)** and **FAILS on the candidate** with `alembic upgrade head failed:
    psycopg.errors.DuplicateFunction: function "auth_access_state" already exists`. A clean regression:
    base→green, candidate→red, same pristine cluster.
  - Equivalent minimal repro: `alembic upgrade head` → `alembic downgrade 0010` → `alembic upgrade head`
    fails at the re-`CREATE FUNCTION`.
  - Note: this contract gate is `@skipUnless(DATABASE_URL)`, so a contract run without a live DB (the common
    path) skips it and never sees the break — which is how the candidate's suite reported green.
- **Impact:** the forward path (`upgrade head`) and all CS-061b runtime behaviour are correct — every live-DB
  integration proof over `DatabaseAuthRepository` and the production `PooledAuthRepository` passed — but
  **rolling `0011` back and re-applying it is impossible** without manually dropping the 11 functions first,
  and the repo's own migration-reversibility contract (F43.ac3) is red. Any production rollback of the
  CS-061b slice is blocked.
- **Acceptance criteria (for the fix):**
  - `0011.downgrade()` drops every object `upgrade()` created, functions included (`DROP FUNCTION IF EXISTS`
    with the exact signatures, mirroring `0010`), so `upgrade → downgrade → upgrade` and `downgrade base →
    upgrade head` both succeed on a clean cluster.
  - `test_migrations_roundtrip.py` passes with `DATABASE_URL` set; run the reversibility gate against a live
    PostgreSQL in CI (or document why it is skipped) so an asymmetric migration cannot regress green again.
- **Risk if unfixed:** a CS-061b rollback leaves the database in a state where the next deploy's
  `alembic upgrade` crashes, turning a routine revert into a stuck migration during an incident.

### BUG-041 — F61/CS-061c: duplicate-invite / already-member returns HTTP 500 over the live DB (in-memory path returns 409)
- **Feature:** [F61](./FEATURES.md) (CS-061c) · **Priority:** P2 · **Size:** XS · **Pattern:** D2 (DB↔in-memory divergence)
- **Status:** ✅ Fixed (2026-11-25) — `DatabaseAuthRepository.create_invitation` maps only SQLSTATE `23505` and the two documented `P0001` messages to the existing conflict path; all unrelated SQL errors still propagate. Migration `0023` qualifies ambiguous `auth_accept_invitation` column references without changing its signature, SECURITY DEFINER attributes, or grants. Unit tests prove selective translation; live pooled gateway tests prove duplicate pending/member conflicts and concurrent duplicates return 409, and valid redemption succeeds. Evidence: `test_bug041_invitation_conflicts.py` 3/3; `test_cs061c_invitation_database_integration.py` includes live conflict/concurrency/redemption cases; migration roundtrip 4/4. · **Type:** Error-mapping / repository-parity defect · **Found:** 2026-11-17 (Claude review of CS-061c)
- **Root cause:** `auth_create_invitation` (migration `0012`) guards the common conflict cases with
  `RAISE EXCEPTION 'already a member'` and `RAISE EXCEPTION 'pending invitation exists'`, which Postgres
  raises as **SQLSTATE `P0001` (`RaiseException`)**, *not* `UniqueViolation`. But
  `DatabaseAuthRepository.create_invitation` (`auth/repository.py`) only normalizes the conflict when
  `exc.__class__.__name__ == "UniqueViolation"` → `ValueError`; a `RaiseException` falls through and
  re-raises raw. `TenantAuthService.create_invitation` catches only `ValueError` (→ `InvitationConflictError`
  → HTTP 409), so the raw `psycopg.errors.RaiseException` escapes the service and the `POST /invitations`
  handler (which catches only `InvitationPermissionError`/`InvitationError`) returns an unhandled **500**.
  The partial unique index only fires on the narrow concurrent race (two inserts past the `EXISTS` guard),
  so solely that path yields `UniqueViolation`→409; the ordinary sequential duplicate 500s.
- **Reproduction (verified live 2026-11-17, rolled back — no rows persisted):** call
  `auth_create_invitation(maven_tenant,'dupe@x.example','staff',…)` twice → second call raises
  `RaiseException | sqlstate: P0001 | msg: pending invitation exists`. The in-memory repo raises `ValueError`
  for the same case (→ 409), so `test_f61_invitation_contract.py` is green while the production path is not —
  the live-DB test only exercised the invite→accept happy path, not the conflict path.
- **Impact:** re-inviting an email with a live pending invite, or inviting an existing member, returns 500
  instead of the specified 409 — a wrong client contract and a noisy error for a routine, expected case.
- **Acceptance criteria (for the fix):** map `P0001`/`RaiseException` from `auth_create_invitation` to the
  conflict `ValueError` in `DatabaseAuthRepository` (or raise a typed conflict the service catches), so the
  live DB returns 409; add a **live-DB** conflict test (DB-skip pattern) covering already-member and
  duplicate-pending so the DB↔in-memory parity is enforced, not just the happy path.
- **Risk if unfixed:** every duplicate/already-member invite 500s in production; CS-062 onboarding and the
  CS-064 admin surface build on this endpoint and will inherit the wrong status.

### BUG-042 — F61/CS-061c: audit-store outage converts a valid login into a 500 (a genuine auth result is lost)
- **Feature:** [F61](./FEATURES.md) (CS-061c) · **Priority:** P2 · **Size:** S · **Pattern:** D3 (availability coupling)
- **Status:** ✅ Fixed (2026-11-25) — success/failure login audit is best-effort, failures are logged and counted by action, valid login tokens still issue during audit-store outage, and required invitation audit remains fail-closed; `test_f61_audit_contract.py`.
- **Type:** Spec deviation / resilience defect · **Found:** 2026-11-17 (Claude review of CS-061c)
- **Root cause:** `TenantAuthService._audit` (`auth/service.py`) wraps `record_audit` and, on any failure,
  logs and **re-raises**. It is invoked on the login success path (`auth.login.succeeded`) *after* the
  credential + MFA checks pass and the session is issuable. So if the audit store (the `auth_record_audit`
  function / `audit_log`) is unavailable, a user who authenticated correctly receives a 500 and no tokens.
  This contradicts the CS-061c plan's explicit requirement — "wrap so **a genuine auth result is never
  lost**, but a failed audit is surfaced (log + metric)". The locked test `test_f61_audit_contract.py::
  test_audit_failure_is_surfaced` currently encodes the re-raise behavior, so it must be revised with the fix.
- **Impact:** an audit-log DB hiccup becomes a full login/accept outage (availability coupling), and the blast
  radius grows as CS-064b adds admin-action/impersonation audit calls onto the same port. It fails *closed*
  (no security hole), but drops valid sessions the spec says to preserve.
- **Acceptance criteria (for the fix):** for success-path/non-security-critical audit events, emit a
  structured error log **and a metric** and continue returning the issued tokens (never silently swallow,
  never fail-open); reserve fail-closed-on-audit only for events where compliance requires a guaranteed trail
  (document which). Update `test_audit_failure_is_surfaced` to assert the event is surfaced via log/metric
  while the valid login still succeeds.
- **Risk if unfixed:** routine audit-store maintenance or transient load takes down all authentication.

### BUG-043 — F61/CS-061c: invitation-accept rate limit is per-process (in-memory), not shared across gateway instances
- **Feature:** [F61](./FEATURES.md) (CS-061c) · **Priority:** P3 · **Size:** S · **Pattern:** D3
- **Status:** ✅ Fixed (2026-11-25) — removed the invitation route's process-local limiter and added mandatory typed repository operations backed by a canonical-IP-only PostgreSQL table and `auth_svc`-only SECURITY DEFINER functions in migration `0022`. Atomic reservations, independent IP buckets, success-only bucket clearing, rolling-window/lockout expiry, fail-closed invalid inputs, and application-role denial are covered in memory and against separate pooled DB adapters. Evidence: throttle unit tests 8/8; live `test_cs061c_invitation_database_integration.py` 7/7; migration roundtrip 4/4. · **Type:** Defense-in-depth gap · **Found:** 2026-11-17 (Claude review of CS-061c)
- **Root cause:** `create_app` (`api/app.py`) throttles the public `POST /invitations/accept` endpoint with
  `invitation_limiter = LoginRateLimiter()` — an **in-memory** limiter instantiated per app/worker. Unlike
  the CS-061b login throttle, which is DB-backed (`auth_record_login_attempt`/`auth_login_locked`) and
  therefore shared across gateway processes, each horizontally-scaled gateway holds its own accept bucket, so
  the effective brute-force limit multiplies by the worker count and resets on restart/redeploy.
- **Impact:** weaker brute-force protection on an anonymous, token-bearing endpoint under multi-worker/
  multi-instance deployment (the production shape). Single-process dev is unaffected, which is why tests pass.
- **Acceptance criteria (for the fix):** persist accept throttle state by canonical client IP behind a mandatory repository operation and narrowly granted database functions; do not share state across unrelated IPs or add tenant/email/token keys. Prove durable state across independent pools, atomic concurrent reservations, success-only same-IP reset, expiry boundaries, and least-privilege role enforcement through the production gateway path.
- **Risk if unfixed:** token-guessing / enumeration on `/invitations/accept` scales with gateway replicas.

### BUG-044 — F61/CS-061c: `list_invitations` ordering differs between the DB and in-memory repositories
- **Feature:** [F61](./FEATURES.md) (CS-061c) · **Priority:** P3 · **Size:** XS · **Pattern:** D2
- **Status:** 🐞 Open · **Type:** Repository-parity nit · **Found:** 2026-11-17 (Claude review of CS-061c)
- **Root cause:** `auth_list_invitations` (migration `0012`) orders by
  `(pending & not-expired) DESC, created_at DESC` (newest-first), while
  `InMemoryAuthRepository.list_invitations` sorts by `(status != 'pending', created_at ASC)` (oldest-first).
  Both surface pending-first, but the secondary order is reversed, so the admin list order is not a stable
  contract across the fixture and production paths.
- **Impact:** cosmetic/UX only (no security or data-exposure effect), but a contract divergence of exactly the
  BUG-038 class that a UI (CS-064a) could come to depend on.
- **Acceptance criteria (for the fix):** align the in-memory sort to the DB's `created_at DESC` secondary
  order (or vice-versa) and assert the order in a shared contract test.
- **Risk if unfixed:** the admin invitation list orders differently in tests vs production.

### BUG-045 — F61/CS-061b: login never captures the client IP → per-IP lockout collapses into a tenant-wide DoS, and audit logs 0.0.0.0
- **Feature:** [F61](./FEATURES.md) (CS-061b) · also F30/CS-070 (gateway must forward client IP) · **Priority:** P1 · **Size:** S · **Pattern:** D2/D3 (integration gap + wrong aggregation)
- **Status:** ✅ Resolved (CS-070, 2026-11-19) — login/browser-login/refresh now thread the CS-070 trusted-proxy client IP (`scope["client_ip"]` via `_client_ip`) into both the throttle and the CS-061c audit entry, and `_route_slug` stops the login body overriding the routed tenant. Regression `test_cs070_client_ip.py` (two IPs independent, trusted vs untrusted XFF, real audited IP) passed independent review. **Caveat (BUG-057):** effective only with routing enabled **and** `TRUSTED_PROXY_CIDRS` set; the empty default collapses to the direct peer IP. · **Type:** Security/availability defect (throttle mis-keying) + audit-integrity gap · **Found:** 2026-11-17 (Claude review of the committed auth surface)
- **Root cause:** `auth/api.py` `login` / `browser_login` call `service.login_json(...)` / `login_browser(...)`
  **without** `client_ip`, so it defaults to `"0.0.0.0"`. The CS-061b throttle (`auth_record_login_attempt` /
  `auth_login_locked`, migration `0011:50,52`) locks when `account_failures >= max OR ip_failures >= max`,
  where `ip_failures` counts failed attempts for `(tenant_id, ip)` in the window. Because every login is
  recorded with `ip = 0.0.0.0`, the IP dimension collapses — `ip_failures` becomes *all* failed logins for the
  tenant across every email and every real client. (The `/invitations/accept` route *does* extract
  `request.client.host`; login does not — inconsistent.) Compounding it: Next.js rewrites `/api/*`
  server-side, so even `request.client.host` would be the Next proxy's IP for all users — the same collapse —
  unless a **trusted** `X-Forwarded-For` hop is parsed. The CS-061c audit events (`auth.login.succeeded/failed`)
  likewise record `ip=0.0.0.0` for every login.
- **Reproduction:** (1) **Lockout:** POST 5 failed `/auth/login` for tenant *T* against any email(s);
  `auth_login_locked(T, <any email>, '0.0.0.0', …)` then returns true for **every** user in *T* (tenant-wide),
  because all failures share `0.0.0.0`. A later *successful* login clears only that email's `account` failures
  (`DELETE … WHERE email=…`), not the shared IP failures, so the lockout persists for the full window.
  (2) **Audit:** after any login, `SELECT ip FROM audit_log WHERE action LIKE 'auth.login%'` is `0.0.0.0` on
  every row.
- **Impact:** a single attacker locks out an entire tenant with 5 failed logins (availability/DoS); the per-IP
  brute-force control is non-functional and inverted into a weapon; `audit_log.ip` is forensically useless
  (defeats architecture §14.3). Supersedes the stale BUG-039 "IP throttle absent" note — the IP branch **is**
  implemented in SQL; it is defeated by the missing IP capture.
- **Acceptance criteria (SDD):**
  - **Failing-first** `spec: F61.ac4` — two distinct client IPs each submit `<max` failed logins for the same
    tenant; **neither** is locked (today both share `0.0.0.0` → the tenant locks). **Failing-first**
    `spec: F61.ac5` — an audited login records the real client IP, not `0.0.0.0`.
  - Gateway derives the client IP from a **trusted** source: `request.client.host`, overridden by the
    rightmost-untrusted `X-Forwarded-For` hop **only** when the immediate peer is the configured trusted Next
    proxy; never trust a client-supplied XFF blindly (IP spoofing would evade/weaponize the throttle).
  - Thread `client_ip` through `login` / `browser_login` / the refresh routes into both the throttle and the
    audit entry; keep every existing CS-061b throttle/MFA/reset contract green.
- **Risk if unfixed:** trivial tenant-wide login DoS; no real per-IP brute-force protection; audit trail blind
  on IP.
- **Cross-refs:** the trusted-proxy / forwarded-header boundary is owned by **CS-070**; fix IP capture there and
  consume it in CS-061b.

### BUG-046 — F69/CS-087: `restore()` / `list_including_deleted()` leave `app.show_deleted` on, leaking soft-deleted rows into the rest of the transaction
- **Feature:** [F69](./FEATURES.md) (CS-087) · **Priority:** P3 · **Size:** XS · **Pattern:** D3 (state leak / API asymmetry)
- **Status:** ✅ Fixed (2026-11-28) — `data_access/soft_delete.py`: `restore()` and `list_including_deleted()` now scope `app.show_deleted` to the single operation via a savepoint-backed `_show_deleted_for_operation` context manager (restored on success AND on SQL error), so later reads in the same transaction keep hide-by-default. Test: `test_soft_delete_visibility.py` (4, `spec: F69`) — list/restore then a normal read still hides deleted rows; `test_soft_delete*` (7) + `test_data_access` (14) green. Codex dev / Claude validate. · **Type:** Transaction-scoped visibility leak · **Found:** 2026-11-17 (Claude review of CS-087)
- **Root cause:** In `data_access/soft_delete.py`, `soft_delete()` saves and restores `app.show_deleted`
  (`_show_deleted_for_write` / `_restore_show_deleted_setting`), but `restore()` and `list_including_deleted()`
  call `enable_show_deleted(conn)` (`SET LOCAL app.show_deleted='on'`) and **never** restore it. `SET LOCAL`
  persists to end of transaction, so any later query in the same transaction bypasses the restrictive
  `soft_delete_hidden` SELECT policy and sees soft-deleted rows.
- **Reproduction:** within one `open_session_context` transaction, call `list_including_deleted(conn, 'stores', …)`
  (or `restore(…)`), then run a normal `SELECT` on a Tier-A table → soft-deleted rows appear in the normal read.
  `soft_delete()` in the same position does not leak (it restores the prior setting).
- **Impact:** low today (admin "show deleted"/restore paths typically run in their own request/transaction,
  which ends and resets `SET LOCAL`), but any code mixing a restore/list-including-deleted with an ordinary read
  in one transaction silently defeats the hide-by-default guarantee — the exact inconsistency `soft_delete()`
  was written to avoid.
- **Acceptance criteria (SDD):** `spec: F69` — a test that, within one transaction, calls
  `list_including_deleted` then a normal read and asserts the normal read still hides soft-deleted rows. Make
  `restore()` / `list_including_deleted()` save/restore `app.show_deleted` as `soft_delete()` does (or wrap the
  scoped read in a context manager that resets on exit). Keep `test_soft_delete*` green.
- **Risk if unfixed:** a future admin/restore flow sharing a transaction with ordinary reads silently exposes
  deleted rows.

---

### BUG-047 — F61/CS-061c: invitation accept limiter drops the client-IP key
- **Feature:** [F61](./FEATURES.md) (CS-061c) · **Priority:** P2 · **Size:** XS · **Pattern:** D2 (key aggregation)
- **Status:** ✅ Fixed (2026-11-18) — distinct IP buckets; invitation accept and login-throttle suites pass (15 tests) · **Type:** Availability / rate-limit isolation defect · **Found:** 2026-11-18 (code-quality review)
- **Root cause:** `/invitations/accept` constructs `LoginAttemptKey("invite", "accept", ip)`, but
  `LoginAttemptKey.account()` returns only `(tenant_id, email)`. `LoginRateLimiter` keys failures and locks
  exclusively with that account tuple, so all client IPs share `("invite", "accept")`; the supplied `ip`
  is ignored. One client's failed tokens can lock the endpoint for all clients, and any successful accept
  clears the shared bucket. This is distinct from BUG-043's per-process durability gap and complements it.
- **Reproduction:** send `MAX_FAILED_ATTEMPTS` invalid accept attempts from client A, then attempt a valid
  invitation from client B against the same app instance. Client B receives 429 even though its IP had no
  failures. A success from either client also clears the other's counter.
- **Acceptance criteria:**
  - Add an explicit IP-bucket operation for anonymous invitation acceptance; do not encode endpoint scope
    by overloading the account key or silently discard `ip`.
  - A failures-to-lock sequence from IP A does not lock IP B; failures from A still lock A at threshold.
  - Success clears only the relevant IP bucket; expiry/window boundary and concurrent access remain correct.
  - Keep the CS-061b account lockout contracts and BUG-043's future distributed-persistence requirement
    separate and intact.
- **Risk if unfixed:** a single client can deny invitation acceptance for all clients sharing one gateway.
- **Cross-refs:** related to BUG-043 (distributed persistence); BUG-047 covers distinct-client isolation.

### BUG-048 — F61/CS-061a: arbitrary-claims contract token signer is part of the production service API
- **Feature:** [F61](./FEATURES.md) (CS-061a) · **Priority:** P1 · **Size:** XS · **Pattern:** D2 (test seam exposure)
- **Status:** ✅ Fixed (2026-11-18) — signer moved to test support; auth, gateway, manager UI, and invitation suites pass (38 tests) · **Type:** Security-boundary / testability defect · **Found:** 2026-11-18 (code-quality review)
- **Root cause:** `TenantAuthService.issue_contract_token()` lives on the production service class and can
  sign caller-selected tenant, user, role, and overridden claim values using its private token service. Its
  docstring says it is test-only, but every production service instance still exposes this capability.
- **Acceptance criteria:** move arbitrary-claims signing into test-only support; remove the method from
  `TenantAuthService`; migrate adversarial tests to the test helper; prove the production service no longer
  exposes an unchecked token-minting method. Preserve all existing invalid-claim and cross-tenant tests.
- **Risk if unfixed:** future application code can accidentally use a contract-only signing path to mint
  tokens outside the validated login/refresh flow.

### BUG-049 — F61/CS-061b: repository hardening operations are described as mandatory but are not abstract
- **Feature:** [F61](./FEATURES.md) (CS-061b) · **Priority:** P2 · **Size:** XS · **Pattern:** D2 (interface contract)
- **Status:** ✅ Fixed (2026-11-18) — required DB-backed operations are abstract; incomplete adapter rejected and all production adapters are concrete · **Type:** Adapter completeness / maintainability defect · **Found:** 2026-11-18 (code-quality review)
- **Root cause:** `AuthRepository` says CS-061b hardening operations are mandatory, but methods such as
  `access_state`, `revoke_access_token`, reset, throttle, and MFA operations are ordinary methods that raise
  `NotImplementedError`, not abstract methods. An incomplete adapter can instantiate and fail only when a
  security path calls the missing operation. The mandatory invitation/audit methods already use
  `@abstractmethod`, so enforcement is inconsistent.
- **Acceptance criteria:** make every required persisted repository capability fail at adapter
  construction time (`@abstractmethod`); ensure the in-memory, database, pooled, and test adapters satisfy
  the contract; add a minimal incomplete-adapter test that proves instantiation is rejected. Move
  `set_tenant_status` and `set_user_active` out of the shared production interface/service and into test-only
  fixture support because only `InMemoryAuthRepository` implements them.
- **Risk if unfixed:** an adapter can silently omit revocation or persistence behavior until a live request
  reaches that path.

### BUG-050 — F61/CS-061b/c: dense one-line auth code obscures state transitions and duplicates work
- **Feature:** [F61](./FEATURES.md) (CS-061b/c) · **Priority:** P3 · **Size:** XS · **Pattern:** D4 (code clarity)
- **Status:** ✅ Fixed (2026-11-18) — auth helpers/routes expanded; reset/throttle/invitation suites pass (25 tests) · **Type:** Technical debt / reviewability · **Found:** 2026-11-18 (code-quality review)
- **Root cause:** security-sensitive limiter/reset helpers and invitation route handlers compress validation,
  mutation, exceptions, and returns into semicolon-separated or one-line statements. The reset mint path
  computes the same HMAC digest twice. This style makes ordering and state changes harder to audit.
- **Acceptance criteria:** expand the affected `auth/ratelimit.py`, `auth/reset.py`, and invitation endpoint
  code in `api/app.py` into conventional typed methods/blocks; compute each digest once; preserve externally
  observable behavior and all existing auth/invitation contracts. No unrelated formatting sweep.
- **Risk if unfixed:** reviewers can miss ordering, expiry, or lock-state mistakes in authentication paths.

## Backlog summary

| Story | Feature | Priority | Size | Status |
| --- | --- | --- | --- | --- |
| CS-001 | F1 | P0 | S | ✅ Done |
| CS-002 | F2 | P0 | M | ✅ Done |
| CS-003 | F24 | P1 | XS | ✅ Done |
| CS-004 | F3/F25 | P0 | S | ✅ Done (CS-007 merged) |
| CS-005 | F4 | P0 | XS+S | ✅ Done |
| CS-006 | F23 | P0 | S | ✅ Done |
| CS-007 | F25 | P0 | S | ✅ Done (merged into CS-004) |
| CS-008 | F5 | P1 | M | ✅ Done |
| CS-009 | F29 | P1 | XS | ✅ Done |
| CS-010 | F6 | P1 | M | ✅ Done |
| CS-011 | F7 | P1 | M | ✅ Done (CS-011/015 merged) |
| CS-012 | F8 | P1 | S | ✅ Done |
| CS-013 | F10 | P1 | L | ✅ Done — `compliance/engine.py`; 27 tests pass (claims_legal_accuracy gated on CS-021) |
| CS-013a | F10 | P1 | S | ✅ Done — append-only `rule_eval_log` write path |
| CS-013b | F10 | P1 | S | ✅ Done — half-open waiver expiry on shift date |
| CS-013c | F10/F26 | P1 | XS | ✅ Done — coverage↔law fail-closed reconciliation (VERIFIED-gate stays with CS-021/022) |
| CS-014 | F9 | P1 | L | ✅ Done (via CS-014a/b/c) |
| CS-014a | F9 | P1 | M | ✅ Done |
| CS-014b | F9 | P1 | M | ✅ Done (2026-11-21) |
| CS-014c | F9 | P1 | S | ✅ Done — WAPE acceptance gate passes |
| CS-015 | F12 | P1 | M | ✅ Done (CS-011/015 merged) |
| CS-016 | F11 | P1 | L | ✅ Done (via CS-016a/b/c/d) |
| CS-016a | F11 | P1 | M | ✅ Done |
| CS-016b | F11 | P1 | M | ✅ Done |
| CS-016c | F11 | P1 | S | ✅ Done (2026-11-23) |
| CS-016d | F11 | P1 | M | ✅ Done (2026-11-24) |
| CS-017 | F13 | P2 | S | ✅ Done — grounded (closed-vocabulary) explanation layer + /explain endpoint |
| CS-018 | F14 | P2 | L | Not started (umbrella) |
| CS-018a | F14 | P2 | M | Not started |
| CS-018b | F14 | P2 | M | Not started |
| CS-018c | F14 | P2 | S | Not started |
| CS-019 | F16 | P2 | M | Not started |
| CS-020 | F15 | P2 | M | Not started |
| CS-021 | F19 | P1 | M | In progress — canonical workbook counts 23/7/1. Remaining operational evidence and rule work are tracked in CS-021a–l. |
| CS-021a | F10/F19 | P1 | M | `NY-CALLIN-HOSP` — multi-shift 3/6/8h call-in floors + split attendance/basic-min rate. Needs report/attendance/shift-count contract. |
| CS-021b | F19/F28 | P1 | M | Done (PR #68) — `NYC-FWW-CHANGE-PREMIUM` tiered premiums for injected schedule changes. Production baseline deferred to F14/F74. |
| CS-021c | F19/F24 | P1 | S | ✅ Done (2026-12-05) — `FED-MINOR-1415-OCCUPATION` engine coverage + migration 0050; rule stays VERIFY. Activation split to CS-021i/j/k. |
| CS-021d | F19/F26 | P1 | M | In progress — supervising cert-holder over actual operating intervals + CS-022 effective-date reconciliation. |
| CS-021e | F10/F19 | P1 | M | `NY-SPREAD-10H` — workday grouping, scoped basic-min floor, one-premium-per-workday identity. Needs DB workday model. |
| CS-021f | F19 | P1 | S | ✅ Done (2026-12-05) — `NY-MEAL-EARLY-LATE-START` engine + migration 0054; rule stays VERIFY. Provisioning + LS443 confirmation split to CS-021l. |
| CS-021g | F10/F19 | P1 | M | Done (PR #69) — `NYC-FWW-CLOPEN` $100 clopening premium with a stable pair identity + pair-worked evidence. |
| CS-021h | F14/F19 | P1 | M | `NYC-ESSTA-NO-REPLACE` — trusted runtime producer that derives `protected_leave` from canonical leave records (not request), + integration regression. Gates ESSTA promotion. |
| CS-021i | F19/F24 | P1 | M | Validated (2026-12-06) — trusted duty/equipment producer + canonical station duty roster + assignment/catalog provenance (migration 0058); independently revalidated green (full offline gate + migrate-then-seed suite + round-trip + compat); known-unevaluated sources fail closed; no roster recorded; rule stays VERIFY. Gates promotion with CS-021j. |
| CS-021j | F19/F24 | P1 | S | In review (candidate) — approved, effective-dated equipment classification catalog + migration 0057; ships no approved records (evidence gap); rule stays VERIFY. Gates promotion with CS-021i. |
| CS-021k | F19/F24 | P2 | M | Open — solver per-slot duty wiring into CP-SAT (split from CS-021c). Fidelity only; not a promotion gate. |
| CS-021l | F19 | P1 | S | Open — `store_meal_period_policies` provisioning + LS443 §162(4) confirmation (split from CS-021f). Gates statewide meal-rule promotion. |
| CS-022 | F26 | P1 | XS | ✅ Done — required Coverage-law canonical check on main. |
| CS-023 | F27 | P2 | M | Not started |
| CS-024 | F28 | P2 | S | Not started |
| CS-025 | F17 | P3 | S | Not started |
| CS-026 | F18 | P3 | M | Not started |
| CS-027 | F20 | P3 | L | Design-only |
| CS-028 | F21 | P3 | L | Design-only |
| CS-029 | F22 | P3 | L | Design-only |
| CS-030 | F30 | P1 | M | ✅ Done |
| CS-031 | F31 | P1 | M | ✅ Done — weekly roster view + persist foundation |
| CS-032 | F32 | P2 | M | Not started |
| CS-033 | F33 | P2 | M | Not started |
| CS-034 | F34 | P1 | M | ✅ Done — `rules_admin.py` + 18 tests (F34 AC1–AC8, BUG-014–018 fixed); caveat: missing `unittest.main()` → BUG-019 |
| CS-035 | F35 | P2 | S | Not started |
| CS-036 | F36 | P2 | M | ✅ Done |
| CS-037 | F37 | P2 | M | Not started |
| CS-038 | F38 | P2 | S | ✅ Done — pinned OTel Collector config + `docker-compose.observability.yml`; AC1–AC11 verified, 12/12 tests |
| CS-039 | F39 | P2 | M | Not started |
| CS-040 | F40 | P2 | S | Not started |
| CS-041 | F41 | P2 | S | ✅ Done — observability CI gate (exporter boundary tests + fail-closed AST call-site checker) |
| CS-042 | F42 | P0 | M | ✅ Done — requirements pinned, `.env.example`, `docs/data-platform.md`, roles decision, `load_snapshot` proof |
| CS-043 | F43 | P0 | S | ✅ Done — compose+PgBouncer, reversible migration, backup/restore drill (F43 AC1–AC5 verified) |
| CS-044 | F44 | P0 | M | ✅ Done — `scripts/etl_excel_to_postgres.py`; idempotent, 11 tests pass |
| CS-045 | F45 | P1 | M | ✅ Done — psycopg typed repo + migration 0003 (checkpoints RLS); 7 tests (Claude dev/Codex tests) |
| CS-046 | F46 | P2 | S | Not started |
| CS-047 | F47 | P0 | M | ✅ Done — `docs/schema.md` + migrations `0001`/`0002`, round-trip verified |
| CS-048 | F48 | P1 | S | Not started |
| CS-049 | F49 | P2 | M | Not started |
| CS-050 | F50 | P2 | M | Not started |
| CS-051 | F51 | P2 | S | Not started |
| CS-052 | F52 | P2 | M | Not started |
| CS-053 | F53 | P2 | S | Not started |
| CS-054 | F54 | P2 | M | Not started |
| CS-055 | F55 | P3 | M | Not started |
| CS-056 | F56 | P2 | M | Not started |
| CS-057 | F57 | P2 | S | Not started |
| CS-058 | F58 | P2 | M | Not started |
| CS-059 | F59 | P3 | L | Not started |

### Phase 1 — SaaS multi-tenancy (found 2026-11-12)

| Story | Feature | Priority | Size | Status |
| --- | --- | --- | --- | --- |
| CS-060 | F60 | P0 | M | ◑ Core done via `0001`; unblocked; hardening BUG-020..025 + session middleware remain |
| CS-060a | F60 | P0 | M | ✅ Done via `0001` — tenant-aware schema + composite indexes + maven-demo seed (greenfield) |
| CS-060b | F60 | P0 | S | ✅ Done via `0001` — FORCE RLS + NULLIF policy + non-owner app_rw; hardening BUG-020/021 |
| CS-060c | F60 | P0 | S | ◑ Partial — SET LOCAL pattern impl + RLS-verified; reusable middleware + BUG-025 remain |
| CS-061 | F61 | P0 | M | ✅ Done — CS-061a/b/c (membership split + invite email deferred) |
| CS-061a | F61 | P0 | M | ✅ Done |
| CS-061b | F61 | P0 | S | ✅ Done |
| CS-061c | F61 | P1 | M | ✅ Done — `0012` invitations + append-only audit_log; BUG-041..044 filed |
| CS-062 | F62 | P0 | M | ✅ Done — backend onboarding; wizard/email/billing deferred |
| CS-063 | F63 | P1 | M | Blocked |
| CS-064 | F64 | P1 | L | Blocked (umbrella) |
| CS-064a | F64 | P1 | M | Blocked |
| CS-064b | F64 | P1 | M | Blocked |
| CS-065 | F65 | P1 | L | Blocked (umbrella) |
| CS-065a | F65 | P1 | M | Blocked |
| CS-065b | F65 | P1 | M | Blocked |
| CS-066 | F66 | P1 | M | Blocked |
| CS-067 | F67 | P1 | M | Blocked |
| CS-068 | F68 | P0 | M | Blocked (gate) |
| CS-069 | F69 | P2 | M | Blocked |
| CS-070 | F70 | P0 | S | Ready for independent review |
| CS-087 | F69 | P1 | M | ✅ Done — restrictive soft-delete lifecycle, helper, guard, and schema contract |
| CS-071 | F71 | P1 | M | ✅ Done (2026-11-29) — employee shell and self-scoped authorization |
| CS-072 | F71 | P1 | S | Not started — my-schedule view (published-only, offline-cached) |
| CS-073 | F72 | P1 | M | ✅ Done (2026-11-29) — effective-dated availability, solver enforcement, and employee intake |
| CS-074 | F72 | P1 | M | Not started — time-off / PTO request & approval workflow |
| CS-075 | F73 | P1 | M | ✅ Done (2026-11-30) — time and attendance capture, variance, and audited corrections |
| CS-076 | F73 | P1 | S | ✅ Done (2026-11-30) — no-show detection → F14 cover trigger (idempotent) |
| CS-077 | F74 | P1 | M | Not started — schedule draft edit + live F10/F26 re-validation |
| CS-078 | F74 | P1 | M | ✅ Done (2026-11-29) — schedule publish, immutable versions, and in-app notifications |
| CS-079 | F75 | P2 | M | In progress — open-shift post + atomic claim with legality gate |
| CS-080 | F75 | P2 | S | Not started — employee-initiated shift swap |
| CS-081 | F76 | P2 | M | Not started — fairness objective terms + per-tenant weights |
| CS-082 | F77 | P2 | S | ✅ Done (2026-11-30) — fail-closed credential validity and expiry tracking |
| CS-083 | F78 | P2 | M | Not started — payroll/HCM export contract + reconciliation |
| CS-084 | F79 | P2 | M | Not started — employee PII encryption, read-audit & retention |
| CS-085 | F80 | P2 | M | Not started — forecast accuracy & drift monitoring |
| CS-086 | F80 | P2 | M | Not started — gated retraining, model registry & rollback |
| CS-088 | F11 | P1 | S | ✅ Done — guaranteed weekly hours are a soft, cents-priced fairness term |
| CS-089 | F11 | P1 | S | ✅ Done — one authoritative ISO Monday-start workweek |

### Defects (found 2026-11-12)

| Story | Feature | Priority | Size | Status |
| --- | --- | --- | --- | --- |
| BUG-001 | F2 | P1 | S | ✅ Fixed — proportional allocation and feasibility-floor regressions |
| BUG-002 | F5 | P2 | XS | ✅ Fixed (under CS-009) — fail-closed category coverage |
| BUG-003 | F5 | P1 | S | ✅ Fixed — re-run guard prevents mutable calibration input reuse |
| BUG-004 | F5/F9 | P2 | XS | ✅ Fixed (`9151e2f`) — dominant weather effect, not a compound product (D5) |
| BUG-005 | F44 | P1 | XS | ✅ Fixed — declared PII text-column read policy preserves textual identifiers |
| BUG-006 | F44 | P1 | XS | ✅ Fixed (`9151e2f`) — `columns()` unions all rows' keys (D8) |
| BUG-007 | F44 | P2 | XS | ✅ Fixed (`9151e2f`) — `validate_snapshot` covers `employee_pii` via `KEYS` (D9) |
| BUG-008 | F44 | P2 | XS | ✅ Fixed (`9151e2f`) — `shifts` deduped from a set (D1) |
| BUG-009 | F44 | P3 | XS | ✅ Fixed (`9151e2f`) — `weather_codes` excluded from per-tenant prune |
| BUG-010 | F10 | P2 | XS | ✅ Fixed — structural vocabulary scope retains fail-closed validation |
| BUG-011 | F10 | P2 | XS | ✅ Fixed — secondary shift and break timestamps are validated |
| BUG-012 | F43 | P0 | XS | ✅ Fixed — image-native PgBouncer healthcheck and lifecycle regression coverage |
| BUG-013 | F43/F10 | P0 | XS | ✅ Fixed — transaction-local role and tenant context under pooling |
| BUG-014 | F34 | P1 | S | ✅ Fixed — transition-scoped verification gate |
| BUG-015 | F34 | P2 | S | ✅ Fixed — coverage-gap reconciliation with unbounded validity semantics |
| BUG-016 | F34 | P2 | S | ✅ Fixed — effective-dated version addressing |
| BUG-017 | F34 | P3 | XS | ✅ Fixed — explicit transaction contract and timezone validation |
| BUG-018 | F34 | P2 | S | ✅ Fixed — verified evidence gate and no read-path URL networking |
| BUG-019 | F34 | P2 | XS | ✅ Fixed — `test_rules_admin.py` now runs its tests |
| BUG-020 | F60 | P1 | S | ✅ Fixed (`0004`) — tenants ENABLE RLS + self-policy; app roles see only own tenant; 4 tests |
| BUG-021 | F60 | P2 | S | ✅ Fixed (`0007` + `ensure_partition_rls`) — partition children RLS/FORCE; isolation gate green |
| BUG-022 | F60 | P2 | XS | ✅ Fixed — `app_current_tenant()` fail-closed; catalog-driven test proves 0 rows (not a cast 500) across all 42 tenant_isolation tables |
| BUG-023 | F60 | P3 | XS | ✅ Fixed — explicit global-table categories, application ACLs, and catalog/ETL regression coverage |
| BUG-024 | F60 | P2 | S | ✅ Fixed — partition_migrations helpers (ON ONLY + CONCURRENTLY + ATTACH; no NULL-tenant window) |
| BUG-025 | F60 | P2 | XS | ✅ Fixed — autocommit refused + transaction-local role/tenant (no pool leak); `test_bug025_pooling_session.py` |
| BUG-041 | F61 | P2 | XS | ✅ Fixed — known invitation SQL conflicts map to 409; live pooled route and redemption regressions |
| BUG-043 | F61 | P3 | S | ✅ Fixed — invitation acceptance throttle persists atomically by canonical client IP in PostgreSQL |
| BUG-047 | F61 | P2 | XS | ✅ Fixed — invitation accept failures/clears are isolated by canonical client-IP bucket |
| BUG-048 | F61 | P1 | XS | ✅ Fixed — arbitrary-claims signer exists only in test support |
| BUG-049 | F61 | P2 | XS | ✅ Fixed — enforce required repository methods at adapter instantiation |
| BUG-050 | F61 | P3 | XS | ✅ Fixed — explicit auth state transitions and one digest calculation per reset |
| BUG-051 | F61 | P2 | S | ✅ Fixed — centralized typed pooled repository delegation |
| BUG-052 | F61 | P2 | XS | ✅ Fixed — one JWT validation per protected authorization |
| BUG-053 | F61 | P1 | S | ✅ Fixed — logout revokes access token and presented refresh family |
| BUG-054 | F45 | P2 | XS | ✅ Fixed — strict bounded LIMIT and validated PostgreSQL-range OFFSET before SQL execution |
| BUG-055 | F36/F38 | P1 | M | ✅ Fixed — loopback-only plaintext + fail-closed TLS/mTLS for remote OTLP |

### BUG-051 — F61: centralize pooled auth repository delegation
- **Feature:** [F61](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** ✅ Fixed — centralized typed delegation with pool lifecycle regression coverage
- **Description:** `PooledAuthRepository` repeats pool lifecycle and connection borrowing logic across every method, while many CS-061b/c methods accept untyped `*args`. The duplication makes a security-sensitive adapter harder to audit and lets the wrapper drift from the `AuthRepository` contract.
- **Story:** As an auth maintainer, I want every pooled repository operation to use one shared connection/delegation path and retain the abstract port's explicit signatures, so connection lifecycle and forwarding behavior are consistent and statically reviewable.
- **Acceptance criteria:**
  - Add one private delegation helper that opens a closed pool, borrows exactly one connection, creates the transient database repository, invokes the named operation, and returns its result.
  - Every public adapter method keeps an explicit signature and return annotation matching `AuthRepository`; keyword-only arguments remain keyword-only.
  - Exceptions propagate unchanged and the pool connection context exits on both success and failure.
  - Focused fake-pool tests cover closed-pool open, one borrow/delegation, returned value, keyword forwarding, and exception cleanup.

### BUG-052 — F61: validate access token once per authorization
- **Feature:** [F61](./FEATURES.md) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed — authorization reuses the single validated claim set
- **Description:** `authorize_access_request` calls `authenticate_access_token` and then validates the same RS256 JWT a second time to read `jti` and `iat`. This doubles signature verification on every protected request and splits identity reconciliation from the claims that drive revocation checks.
- **Story:** As a gateway operator, I want authorization to validate a signed token once and carry its validated claims through canonical membership and revocation checks, so each request has one consistent validation result and avoids duplicate crypto work.
- **Acceptance criteria:**
  - A private helper returns both reconciled `Principal` and the validated claims from one `validate_access_token` call.
  - `authenticate_access_token` retains its existing public return contract and errors.
  - `authorize_access_request` derives UUID `jti` and UTC `iat` only from the helper's validated claims and fails closed for malformed claims.
  - Tests assert exactly one validation call per authorized request and cover invalid signature, missing/malformed `jti`/`iat`, inactive membership, and revocation outcomes.

### BUG-053 — F61: persist single-session logout revocation
- **Feature:** [F61](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Fixed — logout revokes the presented access token and known refresh family
- **Description:** `revoke_token(jti)` writes hard-coded fixture tenant/user UUIDs, which violates real tenant/user foreign-key identity and cannot safely revoke the caller's actual session. The reachable `/auth/logout` route only clears cookies, leaving the access token usable until expiry and its refresh family able to mint more credentials.
- **Story:** As a tenant user, I want logout to revoke the presented access token and its presented refresh-token family server-side before dropping browser credentials, so the logged-out session cannot continue making protected requests or rotate refresh credentials.
- **Acceptance criteria:**
  - The service accepts the access-token credential, validates it and reconciles canonical membership, then persists the token's actual `jti`, tenant, user, and expiry; callers cannot supply identity/JTI fields independently.
  - If a refresh cookie is present and maps to a live record, revoke its family using the stored digest lookup; never store/log raw refresh secrets.
  - `/auth/logout` uses the same unambiguous access credential extraction as protected routes and only accepts the browser refresh cookie for family revocation.
  - Missing, expired, malformed, or ambiguous credentials still produce idempotent logout and clear both cookie paths; valid credentials are revoked before returning success. Persistence errors are not swallowed as successful revocation.
  - Tests cover bearer and browser-cookie logout, subsequent access rejection, refresh-family rejection, absent/expired/duplicate credential cookie-clearing, and correct real tenant/user/JTI/expiry arguments.

### BUG-054 — F45: bound and validate repository list pagination
- **Feature:** [F45](./FEATURES.md) · **Priority:** P2 · **Size:** XS
- **Status:** ✅ Fixed (2026-11-25) — `limit` is a strict non-boolean integer in 1..1000 and `offset` is a strict non-boolean integer in the PostgreSQL `bigint` range; malformed values fail before cursor use. `test_data_access.py::RepositoryPaginationTests` covers adversarial values and boundaries.
- **Description:** `Repository.list()` converts `limit` and `offset` with `int()` but does not reject negative values or cap page size. PostgreSQL treats a negative LIMIT as unlimited, so a caller can accidentally or deliberately retrieve the entire tenant table; negative offsets and lossy values also create surprising behavior.
- **AC1:** `limit` accepts only a non-boolean integer in the inclusive range 1..1000; default remains 100.
- **AC2:** `offset` accepts only a non-boolean integer greater than or equal to zero; default remains zero.
- **AC3:** Invalid pagination raises a descriptive `ValueError` before any cursor or SQL operation is used.
- **AC4:** Valid pagination continues to bind values as SQL parameters and preserves existing filters and ordering.
- **Edge / adversarial cases:** zero/negative limit, limit 1000 and 1001, negative offset, bool, float, numeric string, enormous integer, and invalid arguments on a fake connection that must not execute SQL.
- **Cross-references:** `data_access/repository.py::Repository.list`, `test/test_data_access.py`, F45 repository contracts.
- **Expected outcome:** List reads have a predictable bounded cost and explicit input contract.

### BUG-055 — F36/F38: protect telemetry endpoints and require TLS off loopback
- **Feature:** [F36](./FEATURES.md) + [F38](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Fixed — `test(F36/F38/BUG-055)` `233b44e` + `fix(F36/F38/BUG-055)` `4ae18c3` (merged to `main`): loopback-only plaintext, fail-closed TLS/mTLS for remote OTLP in `otel/telemetry.py`, `127.0.0.1`-bound dev ports, and `otel/collector-config.prod.yaml`. `test/test_bug055_secure_otlp_transport.py` = 21/21 pass. (Status corrected 2026-11-24; the entry had been left Open after the merge.)
- **Description:** The observability compose file publishes OTLP and health-check ports on all host interfaces, while the SDK always sets `insecure=True`. Collector OTLP receivers are unauthenticated. A machine reachable on the host network can submit telemetry or probe health, and telemetry sent to a remote endpoint has no transport encryption.
- **AC1:** Compose publishes development OTLP and health ports on `127.0.0.1` only while preserving service-to-service access on the compose network.
- **AC2:** SDK configuration permits plaintext only for an explicitly recognized loopback endpoint.
- **AC3:** A non-loopback endpoint requires TLS credentials and fails closed before exporter construction when credentials are absent or invalid.
- **AC4:** Production Collector configuration supports TLS and optional client authentication while local compose configuration remains explicitly local-development mode.
- **AC5:** Documentation describes the local-only trust boundary and production TLS/auth settings without committing secrets.
- **Edge / adversarial cases:** IPv4 and IPv6 loopback spellings, hostname aliases, DNS names resolving to loopback, malformed endpoints, remote hostname with missing CA, incomplete client cert/key pair, and accidental insecure override.
- **Cross-references:** `otel/telemetry.py`, `otel/collector-config.yaml`, root `docker-compose.observability.yml`, `test/test_cs036_otel_foundation.py`, `test/test_cs038_otel_collector.py`.
- **Expected outcome:** The collector is not exposed to the LAN by default and remote OTLP transport is encrypted and authenticated.

### BUG-056 — F70/CS-070: tenant routing was unconditionally enabled, 404-ing the existing unprefixed manager-UI calls
- **Feature:** [F70](./FEATURES.md) (CS-070) · also F30 · **Priority:** P2 · **Size:** S · **Pattern:** D3 (integration regression)
- **Status:** ✅ Gated in review (2026-11-19); frontend migration follow-up open · **Type:** Deploy-time integration regression · **Found:** 2026-11-19 (Claude review of CS-070)
- **Root cause:** the CS-070 production app (`api.app.__getattr__('app')`) installed `TenantRoutingMiddleware`
  **unconditionally** (default mode `development`, requiring a `/t/<slug>/` prefix). The manager-UI server
  components still fetch **unprefixed** `/me` and `/stores`, and the shell posts to unprefixed `/auth/login`
  (via the `/api/*` rewrite). With routing active, every non-global unprefixed path returns the cache-safe 404,
  so `uvicorn api.app:app` breaks the authenticated demo. Unit tests passed only because they build `create_app`
  **without** `routing_config`. Contradicts SDD AC3.4 ("routes that do not install tenant routing preserve the
  existing same-origin behavior").
- **Reproduction (verified 2026-11-19):** `create_app` with a default dev `TenantRoutingConfig` → `GET /me`,
  `GET /stores`, `POST /auth/login` all **404**; only `/t/maven-demo/me` reaches the handler.
- **Impact:** running the gateway with the pre-CS-070 frontend breaks login + dashboard.
- **Fix applied in review:** `tenant_routing_config_from_env()` now returns `None` unless
  `TENANT_ROUTING_ENABLED=true`, so the default is the CS-030/CS-061 single-tenant same-origin behavior and
  routing is opt-in (SDD AC3.4). CS-070 tests (which pass `routing_config` explicitly) and `test_api_foundation`
  stay green.
- **Remaining follow-up:** migrate the manager-UI server components + login/session-refresh to the `/t/<slug>/`
  dev topology (and prod subdomains) so routing can be enabled end-to-end; until then the shell runs with routing
  off. Tracked for CS-031–035 / the CS-070 frontend handoff.
- **Risk if unfixed (follow-up):** routing cannot be turned on in a real multi-tenant deploy until the shell uses
  routed URLs.

### BUG-057 — F70/CS-061b: the BUG-045 client-IP fix is inert unless `TRUSTED_PROXY_CIDRS` is configured
- **Feature:** [F70](./FEATURES.md) (CS-070) / [F61](./FEATURES.md) (CS-061b) · **Priority:** P3 · **Size:** XS · **Pattern:** D3 (config-dependent control)
- **Status:** ✅ Fixed in candidate · **Type:** Deployment-config hazard (brute-force control) · **Found:** 2026-11-19 (Claude review of CS-070)
- **Candidate outcome:** Routed production requires a concrete trusted proxy network on both startup paths. PostgreSQL tests verify distinct forwarded addresses reach the restricted pooled authentication service's durable throttle and audit rows. The deployment contract documents the required ingress configuration.
- **Root cause:** `extract_client_ip` trusts `X-Forwarded-For` only when the direct peer is in
  `config.trusted_networks`; otherwise it returns the direct peer IP. `TRUSTED_PROXY_CIDRS` defaults to empty, so
  with routing enabled but no CIDR set, every request behind the Next proxy resolves to the **Next server's IP** —
  the per-IP throttle still collapses to one shared bucket (better than BUG-045's `0.0.0.0`, but not per-client).
- **Impact:** BUG-045 is only truly resolved when the operator configures `TRUSTED_PROXY_CIDRS` with the
  Next/ingress network; a misconfigured deploy silently keeps a tenant-wide-ish throttle collapse.
- **Acceptance criteria:** document `TRUSTED_PROXY_CIDRS` as required when routing is enabled (`.env.example` +
  the routing docs); emit a startup warning (or fail closed) if routing is enabled in production with no trusted
  CIDR; add a test asserting the warning/behavior.
- **Risk if unfixed:** a production deploy believes BUG-045 is fixed while the per-IP throttle is still collapsed.

### BUG-058 — F62/CS-062: `labor_rule_templates` seed is bootstrap-order-dependent (empty on a clean deploy)
- **Feature:** [F62](./FEATURES.md) (CS-062) · **Priority:** P2 · **Size:** S · **Pattern:** D3 (migration/ETL order dependency)
- **Status:** ✅ Fixed in review (2026-11-19) — idempotent post-ETL seed step + documented bootstrap order · **Type:** Order-dependency / provisioning-correctness defect · **Found:** 2026-11-19 (Claude review of CS-062, exposed by shared-DB corruption)
- **Root cause:** migration `0016` seeds `labor_rule_templates` with `INSERT … SELECT FROM` maven-demo's
  `labor_rules`, but on a standard bootstrap `alembic upgrade head` runs the whole chain (including `0016`)
  **before** the ETL (`scripts/etl_excel_to_postgres.py`) loads `labor_rules`. So on a clean deploy the template
  is seeded **empty**, and `onboarding_provision` then refuses every tenant ("jurisdiction has no verified rule
  set") — provisioning (F62.AC4) is silently unmet. It only worked in the dev DB because `labor_rules` were
  already ETL-loaded when `0016` was first applied.
- **Reproduction (verified 2026-11-19):** with maven-demo's `labor_rules` absent, re-applying `0016` left
  `labor_rule_templates` at **0 rows** → `test_cs062 …provision…` failed with `RaiseException: jurisdiction has
  no verified rule set`. Re-running the ETL then the new seed step restored a 31-rule NY template and the suite
  passed 9/9.
- **Fix applied in review:** added `scripts/seed_rule_templates.py` — idempotent `INSERT … SELECT … ON CONFLICT
  (jurisdiction, rule_id, effective_from) DO NOTHING`, run **after** the ETL — and documented the bootstrap
  order **migrate → ETL → seed_rule_templates**. `0016` keeps its best-effort snapshot (a harmless no-op when
  `labor_rules` are absent); `onboarding_provision` already fails safe (refuses) on an empty template.
- **Follow-up:** a fully self-contained template (literal seed independent of ETL, or an ETL-integrated template
  load) would remove the ordering requirement entirely.
- **Risk if unfixed:** a real new tenant is provisioned with **zero** labor rules on a clean deploy.
- **Follow-up done (2026-11-21, CS-012 branch):** the CI `tests` job now runs `scripts/seed_rule_templates.py` after the ETL, implementing the documented `migrate → ETL → seed_rule_templates` order so the onboarding LiveDatabaseTests pass in CI.

### BUG-059 — F8/CS-012: forecast exact-hour validation uses the record's own timezone, not the business timezone
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P1 · **Size:** XS · **Status:** ✅ Fixed (2026-11-21) — `validate_record` now runs the exact-hour check on the `America/New_York`-local time; regression `spec: F8.ac4` covers the `+05:30`→`09:30` case · **Type:** Correctness (validation bypass) · **Found:** 2026-11-21 (Claude review of CS-012)
- **Description:** `validate_record` (F8.ac4) checks `forecast_hour.minute/second/microsecond == 0` against the value's *own* tzinfo, then separately converts to `America/New_York` only for the store-hours check. A timestamp that is on the hour in a half-hour-offset zone is half-past the hour in the business timezone, so a sub-hourly business-time forecast is accepted. This lets demand land on a grid the solver (CS-016a) and hourly throughput join (`throughput_standards`) do not expect.
- **Reproduction (verified):** `2026-01-05T20:00:00+05:30` has `minute == 0` in its own zone but is `09:30` `America/New_York`; `validate_record(...)` **accepts** it for store 5 (open 06–21) even though it is half past the hour.
- **Story:** As a forecast consumer, I want a forecast hour to be an exact clock hour *in the business timezone*, so every record maps to exactly one hourly staffing slot regardless of the producer's timezone representation.
- **Acceptance criteria:**
  - F8.ac4 computes the exact-hour check on the `CANONICAL_TZ`-local time (`forecast_hour.astimezone(ZoneInfo(CANONICAL_TZ))`): `minute == second == microsecond == 0` there, else `TimezoneError`.
  - A record on the hour only in a non-whole-hour offset zone (e.g. `+05:30`) that resolves to `HH:30` business-time is rejected.
  - Existing whole-hour UTC and `America/New_York` inputs still pass; a regression test tagged `spec: F8.ac4` covers the `+05:30` case.

### BUG-060 — F8/CS-012: forecast vocabulary admits the `(per transaction overhead)` pseudo-category and does not pin the taxonomy version
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P1 · **Size:** S · **Status:** ✅ Fixed (2026-11-21) — `load_vocabulary` now reads `product_taxonomy` for the pinned `taxonomy_version` (9 real categories, fail-closed on unknown version); migration `0018` adds a CHECK excluding `(per transaction overhead)`. DB-gated regressions cover the vocabulary and the CHECK · **Type:** Data-integrity / spec gap · **Found:** 2026-11-21 (Claude review of CS-012)
- **Description:** `load_vocabulary` returns `SELECT DISTINCT product_category FROM throughput_standards` and `del`s its `taxonomy_version` argument, so (1) it includes the non-product row `(per transaction overhead)` as a valid category and (2) it does not actually pin the vocabulary to a taxonomy version — the very decoupling CS-012 exists to provide. Migration `0017`'s FK `forecasts(tenant_id, product_category) → throughput_standards` has the same blind spot: a forecast for `(per transaction overhead)` passes both the Python validator and the DB FK.
- **Reproduction (verified):** `throughput_standards` for maven-demo contains 10 rows — the 9 product categories plus `(per transaction overhead)`; `load_vocabulary(conn)` returns all 10, so `validate_set` accepts a forecast whose `product_category == "(per transaction overhead)"`.
- **Story:** As a forecast consumer, I want the forecast vocabulary to be exactly the pinned taxonomy's real product categories, so a forecast can never be emitted or stored for a register-overhead pseudo-row or a stale taxonomy version.
- **Acceptance criteria:**
  - `load_vocabulary` sources the category set from `product_taxonomy` for the given `taxonomy_version` (the pinned `TAX-2023H1-v1` by default), returning exactly the 9 product categories; it honours (does not discard) `taxonomy_version` and fails closed when the version is unknown.
  - The register-overhead row is excluded from the forecast category domain; `validate_set` rejects a record whose category is `(per transaction overhead)`.
  - The DB forecast→category domain is pinned to real categories (e.g. FK to a product-category/taxonomy table rather than `throughput_standards`, or an exclusion of the overhead row), so the database cannot store an overhead forecast; covered by a `spec: F8.ac1` regression test (Python and DB-gated).

### BUG-061 — F8/CS-012: `load_store_hours` keeps only the first weekday's window and ignores non-zero open-time minutes
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P2 · **Size:** S · **Status:** ✅ Fixed (2026-11-25) — per-weekday windows are used by forecast validation, feature generation, and scheduler completeness; opening/closing times ceil minute, second, and microsecond fractions. Regressions cover weekday-specific hours, UTC weekday boundaries, and fractional seconds. **Type:** Correctness (latent) · **Found:** 2026-11-21 (Claude review of CS-012)
- **Description:** `load_store_hours` builds one `StoreOpenWindow` per store via `grouped.setdefault(location_id, (open_time.hour, close_hour, set()))`, so the open/close hours come from whichever weekday row is read first and all other rows only contribute their weekday to `open_weekdays`. A store with different hours by day (e.g. shorter Sundays) is validated against a single day's window. Separately, the close time is rounded up for a non-zero minute (20:30 → 21) but the open time is floored to its hour, so a `06:30` open would wrongly admit a `06:00` pre-open forecast. Latent today because the seeded three stores share uniform, on-the-hour open times.
- **Story:** As a forecast validator, I want each store's open window to reflect its actual per-weekday open and close times, so a forecast is accepted only within the hours that store is genuinely open on that day.
- **Acceptance criteria:**
  - Store hours are modelled per `(location_id, weekday)` (not one window per store), and F8.ac5 validates a record against the window for that record's local weekday.
  - Open-time minutes are handled consistently with close-time minutes (an `HH:30` open excludes the `HH:00` slot), documented in `docs/contracts/forecast-output.md`.
  - A regression test tagged `spec: F8.ac5` covers a store with differing weekday hours and a non-zero open-minute boundary.

### BUG-062 — F8/CS-012: migration `0017` forecast hardening assumes an empty `forecasts` table
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P2 · **Size:** S · **Status:** 🐞 Open · **Type:** Operational safety · **Found:** 2026-11-21 (Claude review of CS-012)
- **Description:** `0017` applies `SET NOT NULL`, a CHECK, two FKs and a unique index directly to `forecasts`. This is safe now because no producer writes forecasts yet, but once CS-014/F9 (or a loaded environment) has rows, the migration will either fail outright (a null, an out-of-range interval, an unknown category/version, or a duplicate live key) or lock the table while validating. There is no pre-check, backfill, or `NOT VALID … VALIDATE CONSTRAINT` staging.
- **Story:** As an operator migrating a populated database, I want the forecast-hardening migration to apply without a long lock or a hard failure on existing data, so enabling the contract does not require downtime or manual cleanup.
- **Acceptance criteria:**
  - A documented pre-migration validation query (or migration step) reports rows that would violate each new constraint before they are enforced.
  - The constraints are added with a non-blocking strategy where applicable (e.g. `ADD CONSTRAINT … NOT VALID` then `VALIDATE CONSTRAINT`, `CREATE UNIQUE INDEX CONCURRENTLY`), or the migration documents why an exclusive lock is acceptable.
  - The runbook states the expected behaviour when pre-existing rows violate the contract (fail-fast vs. quarantine), cross-referenced from `docs/contracts/forecast-output.md`.

### BUG-063 — CI: `check_test_first.py` is a no-op under the `coffee-scheduler/` repo layout
- **Area:** CI gate (`test/SKILL.md` job 2) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Fixed (2026-11-24) · **Type:** CI integrity (silent pass) · **Found:** 2026-11-21 (Claude review of CS-012)
- **Outcome:** `scripts/ci/check_test_first.py` now discovers the project's repo subdirectory with `git -C ROOT rev-parse --show-prefix` and strips the leading `coffee-scheduler/` from each `git log` path before classifying, so `contracts/`, `db/`, `api/`, `agents/`, etc. match again; the ordering decision is extracted into a pure `evaluate(commits, subdir)`. New `test/test_bug063_test_first_guard.py` (9 tests) proves normalisation, the production/test classification regression, the before/after/same-commit/no-test ordering outcomes, and that excluded prefixes keep their meaning; a `""` subdir (sub-tree checkout) is a no-op. Plan: [BUG-063 plan](./docs/plans/BUG-063-test-first-guard-layout.md).
- **Description:** `scripts/ci/check_test_first.py` compares `git log … --name-only` paths (which are repo-root-relative, e.g. `coffee-scheduler/contracts/forecast.py`) against `PRODUCTION_PREFIXES` that omit the `coffee-scheduler/` segment (`"contracts/"`, `"db/"`, …). No path ever matches, so the guard reports "no production files added; nothing to order" for every PR and never enforces test-first. Observed on this PR, which added `contracts/` and `db/migrations/` yet the guard saw no production files.
- **Story:** As a reviewer, I want the test-first guard to actually detect production files in this repo's `coffee-scheduler/` layout, so a PR that lands implementation before its tests is caught.
- **Acceptance criteria:**
  - The guard normalises paths (strips the leading `coffee-scheduler/`) or anchors prefixes to the real tree so `contracts/`, `db/`, `api/`, etc. match.
  - A self-test proves a commit adding production code before its test fails the guard, and a correctly ordered pair passes.
  - The existing excluded prefixes (`test/`, `scripts/ci/`, `docs/`, `db/migrations/versions/`) keep their current meaning after normalisation.

### BUG-064 — CI: test/runtime dependencies (`pytest`, `PyYAML`, `httpx`) are undeclared and only patched inline in CI
- **Feature:** [F6](./FEATURES.md) (test tooling) · **Priority:** P2 · **Size:** XS · **Status:** ◑ Mitigated (inline in CI) · **Type:** Dependency hygiene · **Found:** 2026-11-21 (first real CI run, CS-012)
- **Description:** The suite needs `pytest` (runner), `PyYAML` (`test_cs038_otel_collector.py`) and `httpx` (Starlette/FastAPI `TestClient`), none of which are in `requirements.txt` or `otel/requirements.txt`. The first real CI run failed three times in a row as each surfaced; they were patched by inline `pip install` lines in the `tests`/`migration-roundtrip` jobs. Local runs only passed because those packages happened to be present globally. The inline pins can drift from local environments.
- **Story:** As a contributor, I want the project's test dependencies declared and pinned in one managed file, so local and CI environments install the same versions and a new test dependency is added in one obvious place.
- **Acceptance criteria:**
  - Add `coffee-scheduler/requirements-dev.txt` pinning at least `pytest`, `PyYAML`, `httpx` (and audit for `psycopg-pool`), installed by both Postgres CI jobs in place of the inline pins.
  - `AGENTS.md` documents installing dev requirements before running the suite.
  - A clean environment (only `requirements.txt` + `requirements-dev.txt`) collects and runs the full suite without `ModuleNotFoundError`.

### BUG-065 — F8/CS-012: PostgreSQL interval constraint accepts `NaN` and infinity values
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P1 · **Size:** XS · **Status:** ✅ Fixed (merged, PR #13 `19cc927`) · **Type:** Database contract-integrity gap · **Found:** 2026-11-21 (review of CS-012) · **Status corrected:** 2026-11-24 (was left Open after merge). Residual follow-ups [[BUG-067]] (lock window) and [[BUG-068]] (preflight regression) remain open.
- **Root cause:** Migration `0017_cs012_forecast_contract.py` constrains intervals with only `lower >= 0 AND lower <= p70 AND p70 <= upper`. PostgreSQL `numeric` supports special values. Its ordering semantics treat `NaN` as equal to itself and greater than ordinary numbers, so tuples such as `(NaN, NaN, NaN)` and `(0, NaN, NaN)` satisfy these comparisons. Positive infinity can also satisfy the ordered bounds. The Python `_validate_interval_value` rejects non-finite `Decimal`s, but direct SQL, another writer, or a path that skips `validate_set` bypasses that check.
- **Impact:** Non-finite demand can be persisted despite F8.ac3 requiring rejection. Downstream forecast consumers may fail during arithmetic, serialization, or optimization, and the database currently reports the row as valid.
- **Reproduction:** With a valid tenant, store, category, and taxonomy version, insert a forecast whose interval values are `NaN` (or whose `p70` and `upper` are `Infinity`). The current CHECK expression can evaluate true even though the Python validator rejects those values.
- **Story:** As a forecast consumer, I want PostgreSQL to reject non-finite interval values as well as the Python contract validator, so no writer can persist a forecast that the contract considers invalid.
- **Acceptance criteria:**
  - A new reversible migration adds a database constraint that rejects `NaN`, `Infinity`, and `-Infinity` independently in each of `lower`, `p70`, and `upper`, while continuing to accept finite ordered bounds.
  - A DB-backed regression proves the all-`NaN` tuple, `p70=NaN`, and positive/negative infinity in each interval position are rejected by PostgreSQL. Every attempted row uses valid foreign keys so FK failures are excluded from what is under test; tuples that satisfy the `0017` ordering CHECK assert the violated constraint is `forecasts_interval_finite` (proving the new constraint, not the old ordering CHECK, does the rejecting), while special values that also violate `0017` (every `-Infinity` placement and bound-inverting NaN/`Infinity`) may report either named check and are attributed to the finite predicate separately.
  - The existing Python interval validator and valid finite boundary cases remain unchanged and pass; migration upgrade/downgrade/upgrade remains reversible.
- **Plan:** [BUG-065 plan](./docs/plans/BUG-065-forecast-finite-numeric.md).
- **Resolution (merged — PR #13 `19cc927`; commits `8ed2eb1` fix, `cacffb7` test, `f053b8d` spec):** Migration `0021_bug065_forecast_finite_interval` adds the reversible, per-column `forecasts_interval_finite` CHECK (`v <> 'NaN'/'Infinity'/'-Infinity'` for each of `lower`, `p70`, `upper`), preceded by `lock_timeout` + `LOCK TABLE ... ACCESS EXCLUSIVE` and a preflight that raises an actionable error on pre-existing non-finite rows; downgrade drops only the new constraint. Regressions: `test_database_rejects_non_finite_interval_values` (NaN/±Infinity in each column, ordering-passing tuples attributed to the new constraint by name, finite boundaries accepted) and `test_migration_0021_preflight_rejects_non_finite_legacy_rows` (atomic preflight failure). Verified on disposable PostgreSQL 16.15 — focused contract suite 12/12, migration suite 3/3, upgrade→downgrade→upgrade reversible. Python `_validate_interval_value` unchanged.

### BUG-067 — F8/CS-012: BUG-065 migration is unavailable during an ordinary long-running forecast read
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P2 · **Size:** S · **Status:** ✅ Done (2026-11-26) · **Type:** Migration availability / deployment risk · **Found:** 2026-11-21 (independent review of merged BUG-065)
- **Root cause:** `db/migrations/versions/0021_bug065_forecast_finite_interval.py:79` explicitly acquires `LOCK TABLE forecasts IN ACCESS EXCLUSIVE MODE` after setting a five-second local lock timeout. `ACCESS EXCLUSIVE` conflicts with the normal `ACCESS SHARE` lock taken by a `SELECT`, so even a read-only forecast request that remains in its transaction for more than five seconds prevents the migration from beginning. The lock is deliberately held through both the preflight scan and constraint creation.
- **Reproduction (verified on local PostgreSQL 16):** downgrade a disposable database to `0020`; in session A run `BEGIN; SELECT 1 FROM forecasts LIMIT 1; SELECT pg_sleep(7); COMMIT;`; while A is sleeping, run `alembic upgrade head` in session B. At five seconds, B exits non-zero with `psycopg.errors.LockNotAvailable: canceling statement due to lock timeout` at `LOCK TABLE forecasts IN ACCESS EXCLUSIVE MODE`; after A commits, a retry succeeds.
- **Impact:** a deploy can fail whenever an otherwise normal report, API request, or idle-in-transaction reader overlaps the migration. This is an explicitly documented PostgreSQL maintenance-window tradeoff, not a surprise semantic defect; however, the implementation holds the strongest lock for the preflight/table scan too, increasing the unavailable interval beyond the short metadata operation PostgreSQL necessarily requires.
- **Story:** As an operator, I want the finite-interval migration to minimise the exclusive metadata-lock window and expose a predictable fail-fast/retry path, so its deployment is reliable on a live forecast table.
- **Acceptance criteria:**
  - Replace the whole-migration exclusive-lock strategy with a concurrency-safe rollout that installs future-write enforcement under a short bounded metadata lock, then performs the legacy check/validation under PostgreSQL's weaker validation lock. It must prevent a writer from slipping an invalid row between enforcement and validation.
  - A PostgreSQL integration regression proves a reader held longer than the configured lock timeout fails the metadata phase fast, reports a retryable lock error, and leaves the revision/constraint state atomic; after that reader releases, a retry succeeds. A separate phase-level test proves long `ACCESS SHARE` reads may coexist with the legacy scan/constraint validation where PostgreSQL permits it.
  - A concurrent writer after enforcement begins cannot commit a non-finite interval, and a legacy non-finite row still gets the named actionable preflight failure without being rewritten.
- **Resolution:** Revision 0021 now installs future-write enforcement as `NOT VALID` under a bounded metadata
  lock; revision 0024 commits that enforcement boundary before legacy preflight, then validates under the
  weaker PostgreSQL lock. A failed legacy preflight stays at 0023 with the constraint installed and
  unvalidated, preserving the row and making cleanup/retry possible. Downgrading 0024 restores the 0021
  enforcement-only state. The original standalone plan is superseded by the combined plan.
- **Verification:** disposable PostgreSQL 16 migration suite 5/5, including lock-timeout/retry, invalid-write
  rejection, validation alongside a held reader, legacy-row retry, downgrade/re-upgrade, and the full F43
  upgrade/downgrade/re-upgrade test. Forecast contract tests are included in the full-suite 484-pass run.
- **Plan:** [BUG-031/067 implementation plan](./docs/plans/BUG-031-067-gateway-lifecycle-and-migration-availability.md).

### BUG-068 — F8/CS-012: BUG-065 preflight regression cannot detect a missing per-column legacy-data check
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P3 · **Size:** XS · **Status:** 🐞 Open · **Type:** Regression-test false negative · **Found:** 2026-11-21 (independent review of merged BUG-065)
- **Root cause:** `MigrationRoundTripTests.test_migration_0021_preflight_rejects_non_finite_legacy_rows` in `test/test_migrations_roundtrip.py:107` inserts only `(lower, p70, upper) = (NaN, NaN, NaN)`. That fixture matches every `OR` arm of `PREFLIGHT_SQL` in `0021`, so deleting or misspelling the `lower`, `p70`, or `upper` arm still leaves the test green. Several isolated values cannot be inserted while `0017`'s `forecasts_interval_valid` CHECK remains installed, so the expanded test must deliberately control that prerequisite rather than describe impossible fixtures.
- **Reproduction:** temporarily remove the `upper IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)` arm from `PREFLIGHT_SQL`; the current all-NaN fixture still raises `BUG-065 preflight`, so the test passes. On a disposable pre-0021 fixture setup that temporarily drops `forecasts_interval_valid`, insert `(lower, p70, upper) = (0, 1, Infinity)`. The altered migration bypasses its preflight and instead fails later at `forecasts_interval_finite` with no cleanup guidance.
- **Impact:** a future edit can silently weaken the operator-facing preflight for one or more columns/special values while the current migration test continues to pass. Operators then receive an opaque DDL constraint error on real legacy data.
- **Story:** As an operator, I want regression coverage to prove the BUG-065 preflight diagnoses each invalid interval column and special value independently, so its recovery guidance cannot regress unnoticed.
- **Acceptance criteria:**
  - Parameterize or otherwise isolate legacy fixtures so `lower`, `p70`, and `upper` are each tested independently with `NaN`, `Infinity`, and `-Infinity`. For cases rejected by `0017` before `0021` can observe them, temporarily drop `forecasts_interval_valid` only in the disposable test setup, restore it after cleanup, and use finite ordered companion values.
  - For every fixture, upgrading from `0020` fails before constraint creation, output includes `BUG-065 preflight`, the revision remains `0020`, and the exact fixture row is unchanged.
  - Include the ordering-passing `(0, 1, Infinity)` case to prove an `upper`-only value gets the actionable preflight rather than a downstream generic CHECK failure; clean every committed fixture and finish at head.
- **Plan:** [BUG-068 plan](./docs/plans/BUG-068-forecast-preflight-test-matrix.md).
### BUG-066 — F8/CS-012: malformed forecast payload types escape as built-in exceptions
- **Feature:** [F8](./FEATURES.md) (CS-012) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Done (2026-11-24, PR #34) · **Type:** Input-validation / error-contract gap · **Found:** 2026-11-21 (review of CS-012)
- **Root cause:** `record_from_dict` and `from_json` in `contracts/forecast.py` construct the dataclasses from JSON values without validating their structure or scalar types. `validate_set` then assumes those types: for example, it calls `.strip()` on envelope versions and performs set membership on `product_category`. Valid JSON with `taxonomy_version: null` therefore raises `AttributeError`; a category array raises `TypeError` because lists are unhashable. `records` with the wrong shape or required keys that are absent can similarly leak `AttributeError` or `KeyError`.
- **Impact:** A malformed forecast from an upstream model or persisted interchange payload can escape the contract-error boundary. Consumers that translate `ForecastContractError` into a client/data-quality response instead surface an unhandled exception or abort a batch with an unrelated error, obscuring which field is invalid.
- **Reproduction:** Parse a structurally JSON-valid envelope with `taxonomy_version: null`, then call `validate_set`; it reaches `.strip()` and raises `AttributeError` instead of a forecast-contract error. A record with `product_category: []` reaches set membership and raises `TypeError`.
- **Story:** As a forecast consumer, I want malformed envelope and record shapes to be rejected with a typed contract error, so bad model output is reported as invalid forecast data rather than an internal exception.
- **Acceptance criteria:**
  - `from_json`/`record_from_dict` reject non-object envelopes or records, missing required fields, a non-array `records` field, and wrong JSON scalar types with a documented typed payload error (a `ForecastContractError` subclass).
  - `validate_set` also validates field types for directly constructed dataclasses before calling string methods, collection membership, Decimal comparisons, or datetime operations; malformed values never leak raw `AttributeError` or `TypeError`.
  - Regressions cover null/numeric versions, an array category, a non-object record, missing required fields, and a non-array `records` value; canonical valid JSON and database-row round trips remain accepted.
- **Resolution:** `InvalidForecastPayload`, a `ForecastContractError` subtype, now reports invalid envelope/record structures, required-field omissions, scalar-type mismatches, invalid timestamps, and malformed decimal input. Direct dataclass validation checks types before string operations, vocabulary membership, and uniqueness-key construction. Focused `test_forecast_contract.py` passes **15 tests**, including canonical JSON and database row round trips; CI PR #34 completed with `Test suite` and `Migration round-trip` passing, alongside lint, review, spec lint, traceability, and test-first guard.
- **Plan:** [BUG-066 plan](./docs/plans/BUG-066-forecast-payload-types.md).

### BUG-069
- **Status:** ✅ Resolved (2026-11-23) by **forward scheduling** (CS-014d), not by editing the roster. **The tempting fix was actively dangerous:** re-pointing enrolled employees at `NYC-DOE-2022-23` would have silenced the error while scheduling **12-year-olds** — minor rules derive age from DOB on the shift date, and the roster's eight enrolled staff were 12–13 in 2023 (13 employees under 18 then, versus 8 today), below NY's legal working age. Failing closed was correct; the eras were incompatible. Instead `agents/demand_forecast/inference.py` scores a **future** week with no observed demand, so the roster stays valid: on 2026-12-07 the youngest employee is 15 and `NYC-DOE-2026-27` covers every scheduling date. Verified end to end — 792 target-free inference rows → 792 contract-validated forecasts → persisted → solver inputs assembled (40 employees) with the original `ComplianceUnavailable` gone. F9.ac27–ac29 (`docs/sdd-cs014d.md`). **Minor legality is still blocked, now by [[BUG-070]]** (a different, previously unreachable defect this uncovered). · **Type:** Cross-story era mismatch (blocked the F11 solver end to end) · **Found:** 2026-11-23 (Claude verification of CS-016b)
- **Feature:** [F11](./FEATURES.md) / [F2](./FEATURES.md) · relates to [[CS-002]], [[CS-004]], [[CS-016b]]
- **Symptom:** `compliance.engine` raises `ComplianceUnavailable: enrolled employee <id> has no school_calendar_days row for <date>` for every minor on any shift inside the demand window, so CS-016 cannot produce a legality-evaluated schedule on the seeded data.
- **Cause:** all 8 enrolled employees carry `school_calendar_id = 'NYC-DOE-2026-27'`, which spans **2026-09-10 .. 2027-06-28**, while every forecast and transaction is **2023-01-01 .. 2023-06-30**. The two ranges do not overlap, so there is no school-session row for a 2023 shift date and the engine correctly refuses to guess a minor's school status. `NYC-DOE-2022-23` (2023-01-01 .. 2023-06-27) is loaded and does cover the demand window, but no employee references it.
- **Why it matters:** this is not a code defect — the fail-closed behaviour is right. It is a roster/demand era mismatch that blocks CS-016b/c/d and any demo claiming legal accuracy. The CS-016b database test documents it by asserting the fail-closed error rather than pretending the data aligns.
- **Options:** (a) point enrolled employees at the calendar covering the scheduling window (`NYC-DOE-2022-23`, plus `NYC-DOE-BASELINE` for 2023-06-28..30) — a CS-002/ETL roster data fix; (b) move the scheduling horizon into 2026-27 and generate forecasts for it, which F9 explicitly cannot support (no annual seasonality, 2023-only history); (c) decide the demo schedules a 2023 period and align the roster accordingly. Option (a) is the smallest honest fix.

### BUG-070
- **Status:** ✅ Fixed (2026-11-23). `compliance/engine.py` now evaluates `role_eligibility`/`ROLE` rules via `_role_eligibility`, reading `value_text` as a pipe-separated **allow-list** of roles permitted for the age band: a listed role PASSes, an unlisted role FAILs and binds, and an unreadable value raises `ComplianceConfigError` rather than passing silently. An allow-list is deliberate so adding a roster role cannot silently widen what a minor may do. **No schema change and no new data were needed** — the rule row already carried `applies_age_min`/`max` (14/15), `unit='ROLE'` and `consequence='Block ineligible roles'`; only the prose value was unusable. `data/apply_minor_occupation_roles.py` (idempotent) rewrites it to `'Register'`, justified by the existing `stations.station_type` data: `Barista` staffs **Espresso** (power-driven machinery, barred), `Shift lead` is supervisory/key-holding (barred), `Register` is cashiering and bagging (permitted). Covered by F10.ac15. Verified end to end: a forward Dec-2026 schedule now builds a CP-SAT model with **real** compliance legality and the minor rules genuinely fire (`NY-MINOR-1415-SCH-SCHOOLDAY`, `NY-MINOR-1617-SCH-DAYBEFORE-MAXHRS`, `NY-MINOR-ALL-MULTIEMPLOYER`). The rule stays `verification_status = VERIFY`: implementing it does not verify it, and [[CS-021]] still owns the primary-source check before any legal-accuracy claim. **The solver is still not usable — see [[BUG-071]].** · **Type:** Unimplemented rule branch (blocked all minor legality) · **Found:** 2026-11-23 (uncovered once [[BUG-069]] stopped masking it)
- **Feature:** [F10](./FEATURES.md) · relates to [[CS-013]], [[CS-021]], [[CS-016b]]
- **Symptom:** evaluating any 14–15-year-old raises `ComplianceConfigError: FED-MINOR-1415-OCCUPATION value_text is not a pipe-separated role list ('Restricted equipment/cooking tasks')`. Since the youngest roster staff are 15 on a forward schedule date, this blocks legality for every enrolled minor and therefore blocks CS-016 end to end.
- **Cause — the message blames the data, but the rule is simply not implemented.** `compliance/engine.py::_judge_rule` opens with `if key == ("role_eligibility", "", "ROLE"): raise ComplianceConfigError(...)`, which fires **unconditionally** for any `role_eligibility`/`ROLE` rule; no code path parses a pipe-separated role list, and no row in `labor_rules` uses that format. So the federal 14–15 occupation restriction is a hard-coded raise rather than a rule evaluation.
- **Scope of the fix:** three things, not one. (1) Implement role-eligibility evaluation in the engine, comparing the proposal's `role` against the roles the rule permits for the employee's age band. (2) Re-express `FED-MINOR-1415-OCCUPATION.value_text` in a machine-readable form over the roster's role vocabulary (`Barista`, `Register`, `Shift lead`) instead of the prose `'Restricted equipment/cooking tasks'`. (3) The rule is still `verification_status = VERIFY`, so it is one of the nine rows [[CS-021]] must verify against primary sources before any demo claims legal accuracy.
- **Why it stayed hidden:** nothing previously evaluated legality for a minor — CS-013's tests cover adult proposals, and BUG-069's calendar failure fired first on every historical date.

### BUG-071
- **Status:** ✅ Fixed (2026-11-23). `legality_from_compliance` now pre-computes only `PER_ASSIGNMENT_METRICS` (`role_eligibility`, `work_window`, `hours_per_day`, `span_hours`, `rate`) and filters the snapshot's rules to that set, so schedule-scoped (`hours_per_week`, `days_per_week`, `rest_hours_between_shifts`), crew-scoped (`certified_staff_on_site`), break-dependent (`break_minutes`) and call-out/posting rules are no longer evaluated against invented facts — they are enforced by the CP-SAT `shift_rules` and `coverage_*` groups instead. The adapter also stops asserting `crew_complete=True` over an empty crew. A single-shift week context remains exact for the day-scoped metrics because `build_model` already allows an employee at most one slot per day. **Measured on a forward Dec-2026 window: exclusions fell from 39,600/39,600 (100%) to 7,116/39,600 (18.0%), leaving 32,484 legal candidates where there were none.** The rules that now bind are exactly real per-assignment minor law — `NY-MINOR-1617-SCH-DAYBEFORE-MAXHRS` (5,136), `NY-MINOR-1415-SCH-SCHOOLDAY` (1,980), `FED-MINOR-1415-OCCUPATION` (990), `NY-MINOR-1415-WINDOW-SCHOOLYEAR` (576) — and no crew rule excludes anything. Covered by F11.ac15. **Two residual findings are logged separately: [[BUG-072]] (a sub-week window is infeasible by construction) and [[BUG-073]] (the pre-computation does not scale to a full week).** · **Type:** Design defect in the legality pre-computation (solver had zero feasible assignments) · **Found:** 2026-11-23 (end-to-end run after [[BUG-070]])
- **Feature:** [F11](./FEATURES.md) · relates to [[CS-016b]], [[CS-013]], [[CS-016c]]
- **Symptom:** on a forward Dec-2026 schedule, `build_model` excludes **39,600 of 39,600** candidate assignments, so the model is trivially infeasible and no objective (CS-016c) could ever be optimised. `NYC-FPC-COVERAGE` alone blocks every candidate; `NY-MEAL-NOON` and `NY-MEAL-EARLY-LATE-START` block most of the rest.
- **Cause:** `agents/scheduler/constraints.py::legality_from_compliance` builds each candidate `Proposal` with `breaks=[]` and **`crew=[], crew_complete=True`** — it asserts the crew is *complete* while passing an *empty* one. Crew/site-level rules (FPC on site, key-holder coverage, peak skill) therefore evaluate against nobody and necessarily FAIL, and break-dependent rules (meal breaks) fail for any span long enough to need a break the solver has not assigned yet. The per-assignment pre-computation is only valid for rules decidable from one `(employee, role, span, day)`.
- **Why this is CS-016b's own design flaw:** the "pre-compute legality, then encode" decision is sound for per-employee rules but was applied to every rule. Worse, the crew-level rules are **already** enforced correctly as CP-SAT coverage constraints (`coverage_fpc`, `coverage_key_holder`, `coverage_peak_skill`), so they are double-enforced — once correctly in the model and once wrongly on a false premise.
- **Fix:** partition the rule set by decidability. (1) Pre-compute and encode only per-employee-shift rules (minor hours/windows/days, multiemployer, spread-of-hours, role eligibility). (2) Leave crew/site-level rules to the existing coverage constraints and never feed them a synthetic crew. (3) Either model breaks as solver decisions before pre-computing meal rules, or declare breaks out of scope for CS-016b and exclude meal rules from the pre-computation, documenting it. (4) Stop passing `crew_complete=True` with an empty crew — claiming completeness that does not hold is what converted "unknown" into "illegal".
- **Blocks:** [[CS-016c]]. An objective over a model with no feasible assignment is meaningless, so this should land before the cost function.

### BUG-072
- **Status:** ✅ Fixed (2026-11-23). Weekly employee bounds are now partitioned by ISO year/week: each touched week retains its full maximum, while a minimum is enforced only for a fully covered seven-day week. Partial-week omitted minimums are exposed as `SchedulingModel.skipped_minimums`, zero minimums add no constraint, and contradictory employee bounds fail early with an employee-named `SolverModelError`. Regression coverage pins sub-week, multi-week, aligned and unaligned-week behavior. · **Type:** Constraint scoped to the wrong horizon · **Found:** 2026-11-23 (solving the BUG-071 fix)
- **Feature:** [F11](./FEATURES.md) · relates to [[CS-016b]], [[CS-016d]]
- **Symptom:** `build_model` on a 2-day target window is `INFEASIBLE`, and `diagnose_infeasibility` names `('legality', 'shift_rules')`.
- **Cause:** the `shift_rules` group applies the roster's **weekly** bounds (`min_hours_week`, `max_hours_week`) to whatever window it is given. Most employees carry `min_hours_week = 32`, but a 2-day window caps them at 2 x 8 = 16 hours, so the minimum is unsatisfiable by construction. The diagnosis is correct and useful — the constraint is simply scoped to the wrong horizon.
- **Fix:** either pro-rate the weekly bounds to the window length, apply them only when the window spans a full week, or refuse a sub-week window with a typed error instead of emitting a confusing `INFEASIBLE`. A typed refusal is the smallest honest option and keeps the weekly bound meaning what it says.
- **Note:** this is not what BUG-071 fixed. BUG-071 removed the universal legality exclusion; this is a separate horizon-scoping defect that the now-solvable model exposed.

### BUG-073
- **Status:** ✅ Fixed (2026-11-23). `legality_from_compliance` now owns a closure-local immutable snapshot cache keyed by `(tenant_id, employer_id, employee_id)`, so all candidate spans for one employee reuse the same compliance snapshot and per-assignment rule filter. The cached snapshot is still copied before judging, preserving verdict semantics and preventing mutation of shared rules, days, or waivers; separate adapters do not share cache state. Offline and rollback-gated checks pin reuse across days and stores plus the snapshot's span independence. · **Type:** Performance / scalability · **Found:** 2026-11-23 (solving the BUG-071 fix)
- **Measured on real data (2026-11-23), forward Dec-2026 windows:** build time 1-day **13.4s** (495 slots, 19,800 vars), 3-day **53.7s** (1,485 / 59,400), 7-day Mon-Sun **188.8s** (3,465 / 138,600). A full week previously did not finish in **over 12 minutes** and had to be cancelled, so a week is now buildable for the first time. `skipped_minimums` is **40** for the 1-day and 3-day windows (every employee's minimum correctly skipped on a partial week) and **0** for the Monday-Sunday week (exactly one fully covered ISO week, so the minimum applies) — BUG-072's scoping confirmed end to end. Build time is still superlinear (7x the slots costs 14x the time), which is [[CS-092]], not this fix.
- **Feature:** [F11](./FEATURES.md) · relates to [[CS-016b]], [[CS-016d]]
- **Symptom:** building the model for a 2-day window takes seconds; a full 7-day window did not finish in over 12 minutes and had to be cancelled.
- **Cause:** `legality_from_compliance` calls `compliance.load_snapshot` once per unique `(employee, location, day, span)` candidate. The `@cache` only de-duplicates identical tuples, so a week of 3 stores x 40 employees x every candidate span is tens of thousands of snapshot loads, each its own set of database round trips.
- **Fix:** load the snapshot once per `(employee, week)` and reuse it across that employee's candidate spans — the snapshot is employee- and week-scoped, not span-scoped, so nothing per-candidate changes. Consider also narrowing the candidate span grid before evaluation.
- **Why it matters:** [[CS-016d]] carries the performance target "solve a full week for all 3 stores within an agreed time budget". That target cannot be assessed until this is addressed, and a full-week feasibility answer is currently unobtainable.

## P1 — F11 solver follow-ups (raised by the BUG-072/BUG-073 review, 2026-11-23)

### CS-088 — Make guaranteed weekly hours a soft fairness term
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-24)
- **Summary:** Guaranteed weekly hours now use a non-negative, integer-cents shortfall objective only for fully covered ISO weeks. The default weight weakly prefers meeting the commitment, while legal feasibility and the hard weekly maximum remain unchanged; offline fixtures prove an unavoidable shortfall stays feasible, records its penalty, and responds to weighting.
- **Description:** `min_hours_week` is currently a **hard** CP-SAT constraint. BUG-072 scoped it correctly to fully covered ISO weeks, but hardness itself is the deeper problem: a guaranteed-hours commitment can contradict the law. A minor whose lawful slots total fewer hours than their minimum makes the model infeasible with **no legal remedy** — the only "fix" would be to schedule them illegally.
- **Detailed specifications:**
  - Move `min_hours_week` out of the `shift_rules` hard group and into the objective as a shortfall penalty, so an unmeetable guarantee costs the schedule rather than destroying it.
  - Note that weekly hour bounds are **not** in F11's stated shift-rules list ("min/max length, 30-minute increments, max 5 consecutive days, 10h rest, no split shifts"); guaranteed hours look much more like [[CS-081]]'s fairness objective, so align with that story rather than duplicating it.
  - Keep `max_hours_week` hard: a ceiling can always be satisfied by scheduling less.
  - Report the shortfall per employee and week so a manager can see who was under-booked and why.

### CS-089 — One authoritative definition of "week"
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-24)
- **Summary:** The ISO Monday-start workweek is now the shared helper for weekly bounds, guaranteed hours, slot indexing, compliance proposal context, and overtime. Overtime is calculated per ISO week rather than over a whole target window, correcting multi-week schedules while preserving Monday-to-Sunday behaviour.
- **Description:** Three different notions of a week are now in play and nothing reconciles them: BUG-072's hour bounds use the **ISO week** (`date.isocalendar()`), `legality_from_compliance` passes `week_start = inputs.target_window[0]` as the compliance week, and the employer's payroll or contractual week may be neither. Minor weekly caps, overtime thresholds and guaranteed hours are all week-relative, so a mismatch silently mis-enforces the law.
- **Detailed specifications:**
  - Decide and record the authoritative week (most likely tenant-configured, defaulting to Monday) and thread it through the hour bounds, the compliance week context, overtime, and any fairness term.
  - A non-Monday-aligned seven-day window currently covers no ISO week fully, so no minimum applies. That is safe but surprising; the chosen definition must make it explicit rather than incidental.
  - Add a test that the same seven days produce the same weekly verdicts regardless of which weekday the window starts on, once the definition is tenant-anchored.

### CS-090 — Let the compliance engine reuse an open session
- **Feature:** [F10](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Description:** `compliance.engine.load_snapshot` opens a **new psycopg connection** on every call (`psycopg.connect(url)`), runs `prepare_session`, then issues roughly seven queries. BUG-073 cut the call count from tens of thousands to one per employee, but each remaining call is still a fresh connection and the caller already holds an RLS-scoped session.
- **Detailed specifications:**
  - Accept an optional open connection (already inside a transaction with the tenant GUC set) and skip both the connect and `prepare_session` when given one, keeping the current behaviour when not.
  - Preserve the existing fail-closed guards: refuse autocommit, refuse a non-`app_rw` role, require the tenant context.
  - Benefits every caller, not just the solver; the solver should then pass its own session.

### CS-091 — Price the premiums the per-assignment pre-computation cannot see
- **Feature:** [F11](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Done (PR #67) · **Developer:** Codex + Claude · **Started:** 2026-12-05 · **Duration:** ~1d
- **Description:** CS-016c prices premiums from `SchedulingModel.premiums`, which only carries verdicts from `PER_ASSIGNMENT_METRICS`. BUG-071 deliberately excluded crew- and schedule-scoped rules from the pre-computation, so premiums arising from them — Fair Workweek change premiums (`advance_notice_days`, `premium_amount`) and anything crew-dependent — are **never priced**. The objective therefore understates premium cost, and the solver cannot trade a premium off against the labour cost that triggers it.
- **Detailed specifications:**
  - Enumerate which premium-bearing rules are schedule- or crew-dependent and therefore invisible to the per-assignment pass.
  - Encode those premiums as CP-SAT expressions over the assignment variables, in the same half-hour and cents units the objective already uses, rather than pre-computing them per candidate.
  - Assert that a schedule incurring a Fair Workweek premium costs more than an equivalent one that does not.

### CS-092 — Make the model build scale to a full week
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-23) · **Developer:** Codex (dev+tests), Claude (verification) · **Started:** 2026-11-23 · **Duration:** ~1d
- **Description:** Separate from BUG-073's snapshot loading, `build_model` rebuilds a per-store-hour variable list by scanning **every** slot for every `(store, day, hour)` and again for each coverage rule, and the objective repeats the same scan. That is roughly employees x slots x hours work in Python, so a full week remains slow even once snapshots are reused. [[CS-016d]] carries the performance target "solve a full week for all 3 stores within an agreed time budget", which cannot be met until the build itself is linear.
- **Outcome:** `build_model` now builds every slot lookup once (`SlotIndex` in `agents/scheduler/shifts.py`: per-day, per-ISO-week and per-store-hour buckets plus precomputed start/end datetimes and integer elapsed minutes) and `agents/scheduler/objective.py` reads the same index instead of repeating the scan. Profiling first showed the cost was **two** things, not one: 47.3M `_slot_start`/`_slot_end` calls from an O(slots²) rest scan nested **inside** the per-employee loop computing an employee-independent gap, and ~15.9M pairwise `left + right <= 1` constraints. Indexing alone would have left the second, so the minimum-rest rule is now one `AddNoOverlap` per employee over optional intervals of size `duration + rest`; two such intervals overlap exactly when the gap is under the rest, so the rule is unchanged. `AddNoOverlap` takes no `OnlyEnforceIf`, so each interval's presence literal is a reified `active <=> assign AND shift_rules`, which keeps F11.ac13's infeasibility attribution working.
- **Measured (3 stores, 40 employees, 06:00-21:00, stub legality):** build **13.9s → 0.4s** (1 day), **57.8s → 1.3s** (3 days), **3.4s** (7 days), **7.0s** (14 days) — a 14-day window had never been buildable. Growth is now linear in slots. Constraints over 3 days fall from roughly 15.9M to 288k. The full test suite's CS-016b file and CI's Test suite both benefit.
- **Equivalence:** proven by enumerating the **entire feasible set** of a tiny fixture (2401 solutions, digest `ebb4fb94e397f9bac5b6f86c702876fc563c7d1024b3da8a5c912f31e7eaabf0`) and matching the pairwise encoding at `ba2a162` exactly, plus identical objective values (26900 and 38300). The plan's original criterion — a hash of the chosen assignments — was **wrong and was corrected**: the objective has ties, so re-encoding changes which tied optimum CP-SAT reaches first.
- **Not claimed:** solve time. Neither encoding proves optimality on the three-day, four-employee fixture inside 150s; both reach 38300 in under a second and stall. Measured on both trees, so it is pre-existing and is tracked as [[CS-093]].
- **Detailed specifications:**
  - Index slots once by `(location, day)` and by covered hour, then reuse the index across every coverage rule, the station capacity constraints and the objective.
  - Record the measured build and solve time for a one-day, seven-day and fourteen-day window so the CS-016d budget is set against evidence.
  - No change to any constraint's meaning: the same model, built faster, asserted by comparing the objective value and chosen assignments before and after on a fixed seed.

### CS-093 — Give the solver a stopping rule instead of waiting for proven optimality
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** M
- **Status:** ✅ Done (2026-11-23) — `agents/scheduler/solve.py` (`SolverStopPolicy`, `SolveResult`, `classify_outcome`, `solve_schedule`), spec `docs/sdd-cs093.md` (F11.ac41–ac50), tests `test/test_cs093{a,b,c}_*.py`, measurement `scripts/measure_solver_scale.py` + report `reports/cs093_solver_scale.md`. Plan `docs/plan-cs093-solver-stopping-rule.md`. Developer: Claude (plan by user; Codex review pending).
- **Description:** Measured during [[CS-092]] on **both** the old pairwise and the new interval encoding: a three-day, four-employee fixture reaches objective 38300 in under a second and then **cannot prove optimality within 150s**. [[CS-092]] made the model *build* linear (a 14-day window builds in 7s), so the build is no longer the wall — the optimality proof is. [[CS-016d]]'s target, "solve a full week for all 3 stores within an agreed time budget", is unreachable as stated because it implies proven optimality.
- **Outcome:** A single public solve entry point `solve_schedule(model, *, policy)` wraps the built, objective-bearing model. `SolverStopPolicy(max_time_seconds, max_relative_gap)` is frozen and validated (positive finite time; gap a finite ratio in `[0, 1.0]`) before any solve; the production default is loaded from `SCHEDULER_SOLVE_MAX_SECONDS`/`SCHEDULER_SOLVE_MAX_GAP`, failing closed on an unparseable value. `SolveResult` carries assignments, integer objective, `cp_sat_status`, `best_objective_bound`, a signed finite `relative_gap`, a `stopping_reason`, elapsed seconds and the policy, with a `to_dict()` that reads `optimal`/`optimal` only when CP-SAT genuinely proved it. No incumbent (`UNKNOWN`/`MODEL_INVALID`) raises `NoIncumbentError`; an incumbent outside the accepted gap raises `UnacceptableGapError`; `INFEASIBLE` still raises `InfeasibleModelError` with its assumption-core groups. Every CS-016a/b/c constraint, objective coefficient and deterministic ordering is preserved; the solver still runs single-threaded with `random_seed = 0`.
- **Finding (plan step 2 corrected on evidence):** CP-SAT returns status `OPTIMAL` whenever `relative_gap_limit` is merely *satisfied*, not only when optimality is proven (gap limit 1.0 → `OPTIMAL` over objective 127500 vs the true 38300 in 0.03s). Wiring the accepted gap into `relative_gap_limit`, as the plan said, would therefore stop the search early at a materially worse schedule when the gap is loose, and reject every real full-week schedule when it is tight. So the accepted gap is **decoupled**: CP-SAT gets the time budget and `relative_gap_limit = 0.0` (pursue optimality for the whole budget, keeping `OPTIMAL` honest), and the accepted gap is enforced *after* the solve as a publish guard. Documented in `docs/sdd-cs093.md`.
- **Measured (offline synthetic, 3 stores / 40 employees, 06:00–21:00, stub legality; macOS arm64, ortools 9.15, Python 3.14):** 1-day builds 0.5s, solves to a FEASIBLE incumbent objective 142850 / bound 112800 / gap 0.21 at the 30s budget; full week builds 3.9s (576,984 constraints), FEASIBLE objective 749400 / bound 112800 / gap 0.85 at 30s. The large gap is a **weak linear bound**, not a poor schedule. Full table in `reports/cs093_solver_scale.md`.
- **Default:** `DEFAULT_MAX_TIME_SECONDS = 30.0`, `DEFAULT_MAX_RELATIVE_GAP = 0.90` — the time budget is the real limit; the gap guard sits just above the measured full-week gap so a real week publishes with margin while a no-incumbent / near-empty solve is still refused.
- **Tests:** F11.ac41–ac50. CI stays bounded: every solve is capped (≤5s) and asserts the objective value, never an `OPTIMAL` status; the real-scale measurement is opt-in (`scripts/measure_solver_scale.py`), never run in CI. Focused run `python3 -m unittest discover -s test -p 'test_cs093*.py'` → 11 ok in ~15s; scheduler regression set (cs016b/cs016c/bug072/cs092/cs093) → 46 ok; full suite `python3 -m unittest discover -s test` → 482 ok, 76 skipped (DB/Docker-gated), 0 failures.

### CS-097 — Strengthen the scheduler's linear bound so the optimality gap is a real quality guard
- **Feature:** [F11](./FEATURES.md) · **Priority:** P2 · **Size:** M
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~2d (est.)
- **Description:** [[CS-093]] made solving bounded and honest, but the accepted-gap publish guard had to be set to 0.90 because the LP/bound CP-SAT derives is weak: at a 30s budget the full-week best bound (112800) barely moves off the one-day value while the incumbent scales with the week (749400), so the relative gap inflates to ~0.85 even though the incumbent schedule is good. A 0.90 guard therefore refuses almost nothing except a no-incumbent solve, so the gap is not yet a meaningful quality signal.
- **Detailed specifications:**
  - Investigate why the best objective bound stalls (understaffing-slack structure, LP relaxation of the per-hour coverage sums, symmetry across interchangeable employees) and strengthen it (e.g. cuts, symmetry breaking, tighter slack bounds, or warm-start hints) without changing any constraint's meaning.
  - Measure the full-week gap before/after at the fixed 30s budget and record it against `reports/cs093_solver_scale.md`; only then tighten `DEFAULT_MAX_RELATIVE_GAP` to the new achievable value.
  - Keep CI bounded and the `OPTIMAL ⇔ proven` invariant from CS-093 intact.

- **CS-015 full-week evidence:** The Maven seed returned infeasible for December 7–13, 2026 and no incumbent within the existing 30-second solve budget for December 8–14. A separate feasible three-store week passed the real ADK and PostgreSQL path. Compare the direct solver with the same Maven inputs and isolate binding assumptions before changing cost, coverage or staffing policies.

### CS-094 — Require coverage for every open store-hour, not only for hours a slot happens to cover
- **Feature:** [F11](./FEATURES.md) · **Priority:** P1 · **Size:** S
- **Status:** ✅ Done (2026-11-23)
- **Summary:** Coverage now traverses open calendar days using the same weekday predicate as slot generation, rejects degenerate used windows, and raises `SolverModelError` for an open hour with no candidate slot and a positive applicable minimum. Candidate slots that cover an hour but lack a required role retain their existing assumption-group infeasibility diagnosis.

### CS-095 — Make database-gated tests skip when the database is unreachable
- **Feature:** [F11](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Description:** `test_cs016c_objective.py::DatabaseObjectiveTests::test_ac21_real_one_day_objective_builds` **errors** with `psycopg.OperationalError` instead of skipping when `DATABASE_URL` points at no server. Reproduced identically on `ba2a162`, so it is pre-existing, and it passes against a live database — but the skip-gate is what lets the suite run without Postgres, and one test escaping it makes a no-database run report a failure that is not one.
- **Detailed specifications:**
  - Audit every DB-gated test for the `psycopg.connect(DSN, connect_timeout=3)` skip-gate and make the gate cover the whole connection path, including connections opened inside the test body or a fixture.
  - Assert the behaviour: with an unreachable DSN the suite reports skips and zero failures.
  - Keep the rollback-only `conn.transaction()` plus `_Rollback` pattern unchanged; this is only about the gate.

### CS-096 — Coverage rules are matched by free text, so both key-holder rules apply at both open and close
- **Feature:** [F11](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** Not started · **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Description:** `_coverage_rules(inputs, *terms)` in `agents/scheduler/constraints.py` selects coverage rules by substring-matching the terms against `rule_id + description + basis`. `_coverage_rules("key", "holder")` therefore returns **both** `COV-KEYHOLDER-OPEN` and `COV-KEYHOLDER-CLOSE`, and the key-holder loop applies **every** matched rule at **both** the open hour and the close hour. With both rows seeded at headcount 1 this is a redundant `>= 1` and harmless, but it is a latent correctness bug: a tenant who sets `COV-KEYHOLDER-OPEN` to 2 and `COV-KEYHOLDER-CLOSE` to 1 would get **2 key-holders required at close** as well as at open, and vice versa. The same free-text selection means any future coverage rule whose description shares words with another is silently conflated. Found during the CS-094 review; not introduced by it.
- **Detailed specifications:**
  - Match coverage rules by their canonical `rule_id`, as [[CS-092]]'s BUG-072 did for `shift_rules` (`RULE_MIN_REST_HOURS` etc.), rather than by free-text terms over the description.
  - Apply `COV-KEYHOLDER-OPEN` only at the open hour and `COV-KEYHOLDER-CLOSE` only at the close hour, so differing headcounts are honoured per edge.
  - Fail closed with a typed error naming the rule id when an expected coverage rule is absent, keeping the current "missing rule" behaviour.
  - Add a test with `COV-KEYHOLDER-OPEN = 2`, `COV-KEYHOLDER-CLOSE = 1` asserting the open hour requires 2 and the close hour requires 1, which fails under the current matcher.

- **CS-015 follow-up:** Opening and closing key-holder rules now bind to their own canonical ID and hour. Remaining work covers the other free-text rule matches.

### BUG-074 — Half-hour closing admits shifts after the store closes
- **Status:** Fixed on the CS-011/015 branch.
- **Finding:** Exact clock-hour forecast buckets rounded 20:30 to a 21:00 bucket boundary, and solver slots inherited that boundary as the latest allowable shift end.
- **Validation:** The regression requires an exact 12:30 shift limit and coverage of the open portion of the final 12:00 bucket, and half-hour staffing capacity in the objective. The real three-store integration fixture also asserts every shift ends by the configured close.

### BUG-075 — Tenant sessions can reuse a named statement across PgBouncer transactions
- **Status:** Fixed on the CS-011/015 branch.
- **Finding:** A forecast write over PgBouncer transaction pooling raised `DuplicatePreparedStatement` after a logical connection was replaced. Scoped tenant sessions now disable named prepares.
- **Validation:** The live workflow seeds an older forecast, reads from fresh scoped sessions, and runs through a one-backend PgBouncer pool. The mode assertion queries the PgBouncer admin console in autocommit mode.

### BUG-076 — Traceability requires standalone acceptance tags on test fixture helpers
- **Status:** Fixed on the CS-011/015 branch.
- **Finding:** The checker applied its missing-tag rule to every Python file under `test/`, but only indexed discoverable test modules.
- **Validation:** The nested-checkout regression edits an imported fixture helper and a tagged test. It still proves changed tests without tags fail the gate.

### BUG-077 — Migration `downgrade base` fails: role `auth_svc` cannot be dropped (reversibility regression)
- **Feature:** [F43](./FEATURES.md).ac3 / [F61](./FEATURES.md) (CS-061a/b/c) · **Priority:** P1 · **Size:** S · **Pattern:** D4 · relates to [[BUG-040]]
- **Status:** ❌ Not a bug — RETRACTED (2026-11-28). The `downgrade base` failure was a **local artifact**: PostgreSQL roles are cluster-global, so running the round-trip against a scratch database on the shared local server shared the `auth_svc` role (held by the contaminated `coffeeshop` DB), making the role appear undroppable. On an isolated database the round-trip passes — confirmed by CI (`Migration round-trip ✓` on PRs #42/#43, clean container). No reversibility defect exists. · **Type:** Migration reversibility regression (pre-existing on `main`) · **Found:** 2026-11-27 (Claude independent validation during CS-031)
- **Developer:** Unassigned · **Duration:** ~0.5d (est.)
- **Description:** `alembic downgrade base` aborts with `psycopg.errors.DependentObjectsStillExist: role
  "auth_svc" cannot be dropped because some objects depend on it`, so `test_migrations_roundtrip.py`
  (`test_upgrade_downgrade_upgrade_leaves_only_alembic_metadata_at_base` and
  `test_coverage_rules_validity_round_trips`) **fails** — violating F43.ac3 (every migration round-trips).
  Migration `0010`'s own downgrade correctly drops its functions then `DROP OWNED BY auth_svc` + `DROP ROLE
  auth_svc`, so a **later** auth migration (one of `0011`–`0022`, which also reference `auth_svc`) creates an
  object that still depends on `auth_svc` — a function it owns, or an EXECUTE grant — that its own downgrade
  does not clean, so by the time the chain reaches `0010` the role is still undroppable.
- **Reproduction (verified 2026-11-27):** on a **fresh** scratch database with **only** the `main` chain
  (`alembic upgrade 0025`, i.e. Codex's `0026` excluded) → `alembic downgrade base` raises the error above.
  Reproduces identically with `0026` applied, confirming it is **pre-existing and not CS-031's doing**.
- **Specification (write first):** a test asserting `upgrade head → downgrade base` succeeds on a clean DB
  with **no** residual roles (`app_rw`, `app_ro`, `secrets_rw`, `auth_svc`) — i.e. extend the existing
  round-trip role check to include `auth_svc` so the regression is pinned.
- **Proposed fix:** make each auth migration's downgrade fully reverse its `auth_svc` footprint (drop the
  functions it created and revoke its grants), and/or add a defensive `DROP OWNED BY auth_svc` immediately
  before the `DROP ROLE auth_svc` in `0010` (mirroring the `0001` role-drop fix / BUG-040). Identify the
  specific later migration (`0011`–`0022`) that leaks the dependency and fix it at the source.
- **Risk if unfixed:** `test_migrations_roundtrip.py` stays red; no migration past the auth stack can be
  rolled back to base (recovery runbook / CS-043 reversibility guarantee broken); each new migration that
  depends on `auth_svc` compounds it.

### CS-106 — Give each gateway app ownership of its store and routing connections
- **Feature:** F30 (CS-030), F61 · **Priority:** P2 · **Status:** Implemented locally, pending merge
- **Story:** As a gateway operator, I can restart an application or stop one of two applications in the same process while authenticated store reads keep working.
- **Acceptance:** A second lifespan of the same app can query stores. Stopping a second app leaves the first app's pool usable. Startup and health checks allocate no connections. Fully injected adapters allocate no pool.
- **Maintenance:** Share the exact-name cookie counting rule between access and refresh handlers. Remove the unused unfiltered tenant lookup. Run gateway tests that use no database even when PostgreSQL is offline.
- **Plan and regression coverage:** [CS-106 gateway maintenance](docs/plans/CS-106-gateway-maintenance.md).

### CS-107 — Make changed-file CI checks inspect the scheduler project
- **Feature:** F6 · **Priority:** P2 · **Status:** Implemented locally, pending merge
- **Finding:** Both CI scripts receive `coffee-scheduler/test/...` from Git. Traceability expects `test/...` and the review checklist prepends a second `coffee-scheduler/`, silently skipping files.
- **Acceptance:** From a nested checkout, both gates reject a deliberately untagged test with an unlinked task comment. After correction both pass. Sibling paths are excluded. Both local changes and PR comparison ranges are covered.
- **Implementation:** Share one project-relative, NUL-delimited diff reader. Inspect Python task markers in comment tokens so the checker can scan its own source.

## QA follow-ups — raised by the CS-071 code review (2026-11-29)

### BUG-078 — `employee_published_schedule()` leaks soft-deleted shifts to the employee
- **Feature:** [F71](./FEATURES.md) (CS-071/CS-072) · **Priority:** P1 · **Size:** XS · **Status:** ✅ Fixed (2026-11-29, migration 0029) · **Type:** Soft-delete leak through a SECURITY DEFINER function · **Found:** 2026-11-29 (Claude QA of CS-071)
- **Root cause:** `db/migrations/versions/0027_cs071_employee_identity.py` defines `employee_published_schedule(p_employee_id)` as `SECURITY DEFINER`, so it runs as the function owner and **bypasses row-level security** — including the CS-087 soft-delete RLS (migration `0013`). `schedules`, `shifts`, and `shift_assignments` all carry `deleted_at`, but the function's `WHERE` clause filters only `tenant_id`, `employee_id`, and `status = 'published'` — it never checks `deleted_at IS NULL`. A soft-deleted shift or assignment that still sits under a published schedule is therefore returned to the employee.
- **Impact:** CS-072's `GET /me/schedule` (which reads through this function) can show an employee a shift that was soft-deleted (e.g. a cancelled/removed assignment), contradicting the soft-delete contract. The manager side (direct RLS reads) is unaffected; only the definer path leaks.
- **Story:** As an employee, I only see shifts that are actually live in my published schedule, never soft-deleted ones.
- **Acceptance criteria:**
  - `employee_published_schedule()` adds `a.deleted_at IS NULL AND sh.deleted_at IS NULL AND s.deleted_at IS NULL` (match the soft-delete predicate the RLS policy would apply) so a soft-deleted assignment/shift/schedule is excluded.
  - A DB-gated regression soft-deletes an assignment under a published schedule and proves the employee no longer sees it, while a live assignment still appears; migration reversibility preserved.
- **Note:** `employee_published_schedule()` now requires `deleted_at IS NULL` on assignments, shifts, and schedules. A PostgreSQL regression confirms that the `SECURITY DEFINER` excludes soft-deleted rows and returns live assignments.

### BUG-079 — `a2a` package drift breaks the agent-contract and A2A-observability tests at import
- **Feature:** [F37](./FEATURES.md) / CI · **Priority:** P2 · **Size:** S · **Status:** ✅ Fixed (2026-11-29) · **Type:** Dependency version drift (tests error, not skip) · **Found:** 2026-11-29 (surfaced during CS-071 full-suite run)
- **Root cause:** `agents/a2a_transport.py` imports `SendMessageSuccessResponse` from `a2a.types`, which the installed `a2a` package version no longer exports: `ImportError: cannot import name 'SendMessageSuccessResponse' from 'a2a.types'`. This makes `test_cs011_agent_contracts`, `test_cs011_015_live`, `test_cs015_schedule_workflow`, and the four `test_cs041_observability.BoundaryTests` **error at import** (collection failure), rather than skip. These passed during the CS-093 full-suite run (2026-11-23), so the package drifted since. Unrelated to CS-071 (that code is untouched by it).
- **Impact:** A clean full-suite run reports import errors that are environmental, muddying real-regression signal; and the A2A transport may be broken against the pinned package.
- **Acceptance criteria:**
  - Pin the `a2a` package to a version compatible with `agents/a2a_transport.py` (or adapt the import to the current API), declared in the subsystem requirements.
  - The named tests either pass against the pinned version or skip cleanly behind a documented capability gate when the optional dependency is absent — never error at import.

### BUG-080 — CS-074: `app_employee` can self-approve its own time-off at the database level
- **Feature:** [F72](./FEATURES.md) (CS-074) · **Priority:** P2 · **Size:** S · **Status:** ✅ Fixed (2026-11-30, migration 0033) · **Type:** Defense-in-depth / privilege scope · **Found:** 2026-11-29 (Claude QA of CS-074)
- **Root cause:** Migration `0032` grants `app_employee` `SELECT, INSERT, UPDATE` on `time_off_requests` with a self-scope RLS policy, so the employee role can `UPDATE` **any field of its own row** — including `SET status = 'approved'` — not only the intended `requested → cancelled` cancel. The gateway only ever exposes the cancel transition to employees (approval/denial runs under `app_rw` via the manager endpoints), so this is not reachable through the API, but the raw grant is broader than the intended transition.
- **Impact:** An employee with a direct `app_employee` database session could approve (or otherwise mutate) their own leave, which the solver then honours as a hard day off — bypassing manager approval. Defense-in-depth gap, not an API-reachable exploit.
- **Story:** As an operator, I want the employee role to be able to *cancel* but never *decide* its own time-off, enforced at the database, so a compromised or misused employee session cannot self-approve leave.
- **Acceptance criteria:**
  - The employee role cannot transition a request to `approved`/`denied`; only `requested → cancelled` is permitted for `app_employee` (enforce with a `BEFORE UPDATE` trigger that rejects a non-cancel transition for the employee role, or replace the raw `UPDATE` grant with a `SECURITY DEFINER` cancel function like `employee_remove_availability`).
  - `decided_at`/`decided_by`/`decision_note` cannot be set by the employee role.
  - A DB-gated regression proves an `app_employee` session that attempts `SET status='approved'` on its own request is rejected, while cancel still works and the manager (`app_rw`) path is unchanged.
- **Outcome:** Migration 0033 revoked the `app_employee` UPDATE grant on `time_off_requests`, added the cancel-only `employee_cancel_time_off()` definer, and added a `RESTRICTIVE FOR INSERT` policy that blocks employees from creating approved requests.

### CS-108 — Minor work-permit credential source & enforcement activation
- **Feature:** [F77](./FEATURES.md) · **Priority:** P2 · **Size:** S
- **Status:** 🔲 Open · **Developer:** Unassigned · **Started:** — · **Duration:** —
- **Origin:** QA follow-up from CS-082. The fail-closed solver already enforces `minor_work_permit` validity via `has_valid_credential`, but no `minor_work_permit` rows are seeded or captured anywhere — the Maven roster has no permit source — so enforcement is latent (a minor with no permit credential is simply excluded by the existing minor-eligibility path, not by permit expiry).
- **Description:** Make minor work-permit expiry actually drive scheduling by giving permits a real data source.
- **Detailed specifications:**
  - Add a minor work-permit source to the demo ETL (or a manager capture path) so minors carry an open-ended or dated `minor_work_permit` credential, mirroring the CS-082 `food_protection` backfill.
  - A DB-gated test: a minor with an **expired** `minor_work_permit` on the shift date is excluded from the assignments requiring it; a minor with a **valid** permit is eligible; a minor with **no** permit row is handled per the agreed policy (currently excluded by minor-eligibility).
  - Surface minor-permit expiry in the `/credentials/expiring` 30/7-day tiers alongside FPC.

### CS-109 — Schedule no-show evaluation on a recurring cron
- **Feature:** [F73](./FEATURES.md) · **Priority:** P3 · **Size:** XS
- **Status:** 🔲 Open · **Developer:** Unassigned · **Started:** — · **Duration:** —
- **Origin:** QA follow-up from CS-076. `evaluate(now, grace)` and `POST /attendance/evaluate-no-shows` exist and are tested, but nothing invokes them automatically — detection only runs when a manager triggers it, so a no-show is not flagged until someone asks.
- **Description:** Wire the existing no-show evaluator to run automatically on a short interval.
- **Detailed specifications:**
  - Add an n8n (or equivalent) schedule that calls `POST /attendance/evaluate-no-shows` every few minutes per active tenant, within the manager auth boundary.
  - Idempotency is already guaranteed by the `shift_cover_requests` partial-unique emit, so repeated runs are safe; no code change to the evaluator is expected.
  - Document the cadence and the grace-window config, and add a smoke test that two back-to-back scheduled runs produce exactly one open request per no-show.

### BUG-089 — Explicit production gateway config bypasses trusted-proxy validation
- **Feature:** [F70](./FEATURES.md) and [F61](./FEATURES.md) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Fixed in candidate · **Type:** Startup validation · **Found:** 2026-12-03, Codex review of BUG-057
- **Reproduction:** Construct `TenantRoutingConfig(mode="production", platform_suffix="coffeescheduler.com")` and pass it to `create_app`. App creation succeeds with empty trusted networks even though the environment-driven path now refuses the same production configuration.
- **Impact:** A production launcher using explicit configuration can still silently attribute traffic to the shared proxy IP.
- **Acceptance criteria:**
  - Environment-derived and directly constructed routed production configurations use the same validation and refuse empty and global trusted network ranges.
  - The actual gateway startup test proves rejection and valid explicit startup. Development and disabled routing retain their existing behavior.
  - Live PostgreSQL-backed gateway verification proves trusted client attribution reaches durable throttling and audit, with two synthetic clients behind one proxy.

### BUG-090 — Cover search accepts out-of-range result and evaluation caps
- **Feature:** [F14](./FEATURES.md) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Fixed in candidate · **Type:** Input validation · **Found:** 2026-12-03, Codex verification of the CS-018a candidate
- **Reproduction:** On PostgreSQL 16, run `test_caps_and_none_eligible` in `test/test_cs018a_cover_search.py`. Calling `find_cover` with `limit=0` reaches the database instead of raising. The chained comparison `low <= value <= high is False` also accepts negative and over-limit integers.
- **Impact:** A caller can bypass the configured result and candidate bounds. Invalid inputs may trigger unnecessary database work or an invalid SQL limit.
- **Acceptance criteria:**
  - Both limits reject zero, negative, above-maximum, boolean and non-integer values before database access.
  - Both supported endpoints of each range are accepted, with their documented result and evaluation bounds enforced.
  - The real PostgreSQL cap regression and a no-I/O unit regression pass.

### BUG-091 — Proxy attribution integration test silently uses the database owner
- **Feature:** [F61](./FEATURES.md) and [F70](./FEATURES.md) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Fixed in candidate · **Type:** Integration-test false positive · **Found:** 2026-12-04, Codex review of BUG-089
- **Reproduction:** Run the BUG-089 test fixture with a standard disposable URL of the form `postgresql://postgres@localhost/…`. Its role URL string replacement only matches one user/password spelling. The connection reports `current_user=postgres` and `is_superuser=on`.
- **Impact:** The test can pass while the normal PostgreSQL pooled auth path or grants are broken. A static cluster-wide login can also collide between concurrent fixture runs.
- **Acceptance criteria:**
  - Build the authentication connection from parsed DSN fields and a unique generated role. Assert it is the restricted principal and never the migration owner.
  - Exercise the production `PooledAuthRepository` path with that principal. Confirm trusted forwarded IPs independently persist in throttle and audit.
  - Clean up all fixture-owned roles and resources even when setup or the assertions fail.

### BUG-092 — Routing fixture changes fail candidate-file CI checks
- **Feature:** [F70](./FEATURES.md) and [F68](./FEATURES.md) · **Priority:** P2 · **Size:** XS · **Status:** ✅ Fixed in candidate · **Type:** CI traceability · **Found:** 2026-12-04, Codex review of the BUG-057 candidate
- **Reproduction:** Run spec traceability and the review checklist over the candidate paths, including uncommitted and new files. `test_cs070_routing.py` has no recognized F70 tag, and `test_cs068b_http_isolation.py` embeds a legacy test password in the foreign-token test.
- **Impact:** The BUG-057 and BUG-089 fixture updates would fail CI when committed even if the live tests pass.
- **Acceptance criteria:**
  - Existing routing coverage has correct F70 acceptance tags and the touched-file traceability gate passes.
  - The HTTP isolation test obtains its foreign refresh token without a hardcoded password and retains its original assertion.
  - The candidate-file review checklist and both suites pass.

### BUG-093 — Cover search recommends employees who would exceed their weekly cap
- **Feature:** [F14](./FEATURES.md) and [F11](./FEATURES.md) · **Priority:** P2 · **Size:** S · **Status:** ✅ Fixed in candidate · **Type:** Scheduling correctness · **Found:** 2026-12-04, Codex review of CS-018a
- **Reproduction:** In a migrated PostgreSQL 16 CS-018a fixture, set an otherwise eligible replacement's `min_hours_week=0` and `max_hours_week=1`. The target shift lasts two hours, yet the search includes the replacement in its shortlist.
- **Impact:** A manager can be offered cover that exceeds the configured employee availability or hours agreement.
- **Additional regression:** A published Sunday 23:00–Monday 01:00 assignment at another store is ignored when evaluating a two-hour vacancy in the new week for a candidate capped at two hours. The lookup uses the schedule's week label and misses the hour worked inside the target week.
- **Acceptance criteria:**
  - Use the worker's stored weekly cap and canonical scheduled hours when evaluating the replacement, including relevant cross-store shifts.
  - An exact fit is eligible. A shift exceeding the remaining hours is excluded with a bounded reason. Unsupported or contradictory hour evidence fails conservatively.
  - Respect local week transitions and policy for unknown caps. Cover search stays read-only, and ranking uses documented headroom without exposing raw hours.

### BUG-094 — Inconsistent duty evidence can permit a restricted minor assignment
- **Feature:** [F10](./FEATURES.md) and [F19](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** ✅ Fixed in candidate · **Type:** Eligibility correctness · **Found:** 2026-12-04, Codex review of the CS-021c candidate
- **Reproduction:** For a 14–15-year-old Register employee, give station A complete restricted equipment evidence and leave station B without evidence. Evaluating both stations returns PASS. A Barista also passes with a complete header containing no duties, or with a restricted or unknown operation paired with a permitted device label. Finally, trusted cashier evidence flips a separate custom role-eligibility rule from FAIL to PASS.
- **Impact:** Missing or contradictory metadata can erase a known restriction, grant eligibility from an empty record, or bypass another policy's role allow-list.
- **Acceptance criteria:**
  - A known restricted or unresolved duty in relevant evidence cannot be overridden by a missing station, empty record, contradictory classification or permitted device label.
  - The evidence path distinguishes the operation from device type and only broadens eligibility for a complete, consistent, nonempty permitted assignment. Other role-eligibility rules retain their semantics.
  - Solver, publication and claims agree under real PostgreSQL roles. Synthetic tests cover permitted, mixed, missing, and contradictory evidence without changing canonical activation.

### BUG-095 — Minor-duty validation treats missing equipment and partial restrictions as permission
- **Feature:** [F10](./FEATURES.md) and [F19](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** ✅ Fixed in candidate · **Type:** Eligibility correctness · **Found:** 2026-12-04, Codex review of the BUG-094 fix
- **Reproduction:** A complete evidence row with duty `operate_coffee_equipment` and no device classification permits a minor Barista. Putting `automatic_coffee_machine` in the operation field also permits the assignment. An in-force incomplete row documenting power food grinding is ignored for an otherwise allowed Register assignment.
- **Impact:** A device-dependent task can be approved without identifying the equipment. Partial evidence can erase a known restriction.
- **Acceptance criteria:**
  - Operations and equipment use separate validated vocabularies. Equipment-dependent operations require a known, compatible device classification. Device identifiers alone cannot authorize an operation.
  - An active, scoped known restriction remains binding even when its source record is incomplete. Partial evidence never expands the role fallback.
  - Pure and PostgreSQL regressions exercise those cases and a valid complete device-operation pair through scheduling. Keep the canonical rule and real inventory approval unchanged.

### BUG-096 — Minor-duty evidence can be attached to a station at a different store
- **Feature:** [F10](./FEATURES.md), [F19](./FEATURES.md) and [F74](./FEATURES.md) · **Priority:** P1 · **Size:** S · **Status:** ✅ Fixed in candidate · **Type:** Evidence integrity · **Found:** 2026-12-04, Codex PostgreSQL review of CS-021c
- **Reproduction:** For one tenant, put a Barista station at store 18 and assign its station ID to a draft shift at store 17. The minor occupation rule initially denies the Barista. Insert a complete cashier evidence row claiming the store 18 station belongs to store 17. Both separate foreign keys accept it, and publication preflight flips to allowed.
- **Impact:** Wrong-store evidence can broaden eligibility despite an invalid station assignment. Legitimate station evidence is scoped by tenant and actual store as well as station.
- **Acceptance criteria:**
  - Provisioning cannot create evidence for a mismatched tenant, store or station. Existing invalid or archived relationships cannot be used to broaden eligibility.
  - Publication and claim checks reject an assignment with a wrong-store station, and solver consumes only the canonical store mapping.
  - A disposable PostgreSQL regression uses production-like provisioning and application roles to prove wrong-store denial, valid same-store evaluation, and migration reversibility.
## Defects — found during CS-048 development (2026-12-04)

### BUG-099 — ETL prunes weather rows absent from the current snapshot → weekly incremental load wipes prior weeks
- **Feature:** [F44](./FEATURES.md) + [F48](./FEATURES.md) · relates to [[CS-048]], [[CS-044]] · **Priority:** P1 · **Size:** M
- **Status:** ✅ Fixed (2026-12-05) — added a `--weather-only` incremental ETL path (`scripts/etl_excel_to_postgres.py`): `read_weather_snapshot` reads only `weather_forecast.xlsx` (no other workbook required, matching the n8n temp-dir), `load_weather_increment` upserts `weather_codes`/`weather_hourly`/`weather_daily`, **skips the prune**, and verifies by "every window row present in target" instead of total-count equality (so accumulated prior weeks are neither deleted nor flagged as an anomaly). Full-snapshot mode is unchanged. `--weather-only` is rejected with `--include-pii`. `test/test_bug099_weather_incremental.py` pins read/CLI offline + DB-gated no-prior-week-loss, no-collateral-prune, idempotent rerun, and new-window-add. The n8n workflow already invoked `--weather-only`, so it is now runnable. · **Type:** Integration defect (blocked CS-048 n8n activation) · **Found:** 2026-12-04 (CS-048 development)
- **Symptom:** `scripts/etl_excel_to_postgres.py` loads a full-snapshot workbook and, after upserting, runs `DELETE FROM <table> t WHERE <tenant scope> AND NOT EXISTS (SELECT 1 FROM <stage> s WHERE <keys>)` for each table (line ~297). `weather_hourly` / `weather_daily` are in `BULK_TABLES` and are pruned this way. A CS-048 weekly job that builds only a trailing window and runs this ETL would therefore **delete every weather row outside that window** — all prior weeks — defeating the idempotent-accumulation the story needs.
- **Cause:** the ETL is a whole-snapshot reconciler (upsert-then-prune to match the file exactly), with no incremental/append mode. CS-048's design assumed the `ON CONFLICT` upsert alone was sufficient; the prune step was missed.
- **Fix:** add an incremental ETL entry point (e.g. `--weather-only` / append mode) that upserts the window's `weather_hourly`/`weather_daily` rows and **skips the prune** for those tables, so earlier weeks are preserved. Gate it so full-snapshot loads still reconcile as today.
- **Tests:** DB-gated — load week A, then week B via the incremental path; assert week A rows survive and week B is present; load week B twice → row counts unchanged (idempotent). Reproduce against CI's migrate→ETL→seed flow.
- **Why it matters:** until this lands, the CS-048 `n8n/weather_ingest.json` weekly workflow **cannot be safely activated**; CS-048 stays In progress.

### BUG-100 — Labor-compliance tests write to a local database without an explicit test target

- **Feature:** [F10](./FEATURES.md) · **Priority:** P2 · **Size:** S · **Status:** Done · **Type:** Test isolation · **Found:** 2026-12-06 during CS-021j validation
- **Root cause:** `test/test_labor_compliance.py` defaults `DSN` to the Docker Compose database on port 5432. `PostgresIsolation.test_persist_writes_rule_eval_log_under_rls` has no database opt-in and commits its schedule and shift fixtures before it runs the assertion and cleanup. The PgBouncer session test also falls back to the local service on port 6432 without an explicit test target.
- **Reproduction:** With the local Compose database running and `DATABASE_URL` unset, run `env -u DATABASE_URL python -m pytest test/test_labor_compliance.py::PostgresIsolation::test_persist_writes_rule_eval_log_under_rls -q` from `coffee-scheduler/`. On a seeded Compose database with a stale rule schema, the test writes its fixtures and then fails with `UndefinedColumn: column "premium_amount_usd" does not exist`. With no listener it skips, and with a current seeded database it can pass while still writing to the implicit target. The same fallback and writes are present at the pre-CS-021j baseline.
- **Impact:** A unit run can mutate the developer's existing demo database and return results that depend on ambient services and their schema versions. Interruption after the fixture commit can leave test rows behind.
- **Acceptance criteria:**
  - Without `DATABASE_URL`, direct PostgreSQL tests skip before connecting. With an explicitly configured disposable database, the persistence and wrong-tenant assertions still run, and setup errors surface as failures.
  - Without `PGBOUNCER_DATABASE_URL` or `PGBOUNCER_URL`, the PgBouncer test skips before connecting. Either explicit setting still exercises commit and rollback session cleanup.
  - Offline assertions run with both database targets absent. Validate isolation with the Compose ports reachable as well as unreachable. A configured but unreachable or stale database fails visibly, and fixtures are cleaned up after assertion failures.
- **Proposed fix:** Remove the implicit loopback DSNs from this module, gate each integration case on its explicit environment setting, narrow setup exception handling, and retain fixture cleanup for configured databases. Document the disposable targets in the test docstring.
- **Specification** (from the approved CS-111/CS-112/BUG-100 development plan). The direct target is `DATABASE_URL`; the pooler target is `PGBOUNCER_DATABASE_URL`, then `PGBOUNCER_URL`. Missing and blank values are unconfigured. The production compliance engine's own defaults are out of scope, so the tests never call a helper that can resolve one.
  - **BUG-100.1** — With all three variables unset or blank, the offline cases run and the direct persistence, wrong-tenant, and pooler cases each skip with the relevant variable name before any connect, whether or not the Compose ports are reachable. A mocked connect records zero calls.
  - **BUG-100.2** — An explicit direct target runs the persistence and wrong-tenant cases against real RLS. The wrong-tenant denial is paired with a known-good tenant evaluation against the same schema, so a setup failure cannot pass as isolation. An explicit pooler target requires transaction pooling, proves backend reuse across separate logical connections, and checks session cleanup after commit and rollback. Both pooler aliases work, and `PGBOUNCER_DATABASE_URL` wins when both are set.
  - **BUG-100.3** — An explicit target that is unreachable, rejects authentication, or has a stale schema fails the selected case at setup or use; only an absent target skips. The failure output does not contain the target's password.
  - **BUG-100.4** — The persistence case seeds only generated schedule and shift IDs inside one rollback-only transaction, writes through `evaluate(..., conn=conn, persist=True)` under `prepare_session`, and reads the log pinned to the tenant and fixture IDs in that transaction. A fresh connection then finds zero rows for those IDs after a successful run and after a failure raised once rule-evaluation rows exist.
- **Validation:** Codex independently validated Claude candidate `aa2db50` against `bc1f2fd`. Offline: 32 passed, 5 gated skips, zero connection attempts without a target. Disposable PostgreSQL: 36 passed, one pool skip, zero fixture rows after success or injected failure. All four PgBouncer alias and precedence cases passed. Explicit closed, bad-auth and stale-schema targets failed visibly without exposing credentials. Static checks passed.

### BUG-101 — Minor baking/cooking denial cites the hoisting-apparatus rule

- **Feature:** [F10](./FEATURES.md) and [F19](./FEATURES.md) · **Priority:** P2 · **Size:** XS · **Status:** Open · **Type:** Compliance evidence accuracy · **Found:** 2026-12-06 during CS-021j validation
- **Root cause:** The existing `OPERATIONS["baking_cooking"]` entry in `compliance/engine.py` and the CS-021c SDD cite §570.33(c). That paragraph governs hoisting apparatus. The baking and cooking restriction is in §570.33(h), which refers to the limited cooking exceptions in §570.34(c). [29 CFR §570.33](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.33), [29 CFR §570.34](https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.34).
- **Reproduction:** Evaluate an otherwise eligible 14–15-year-old's shift with one in-force, complete station-duty evidence row containing `baking_cooking` and no equipment key. `classify_duty` returns `RESTRICTED` with `29 CFR 570.33(c)`, and the `FED-MINOR-1415-OCCUPATION` failure reason repeats the same citation. The wrong citation is present at the pre-CS-021j baseline and reproduces with an empty catalog.
- **Impact:** The assignment is denied, but the resulting explanation and audit evidence direct reviewers to an unrelated provision.
- **Acceptance criteria:**
  - The coarse `baking_cooking` duty still denies a 14–15-year-old under the current conservative policy, and both the classifier and compliance result cite §570.33(h).
  - The correct citation is reported with an empty catalog and in a mixed cashiering/baking assignment. An equipment approval cannot override the restricted operation.
  - The documentation identifies §570.34(c) as the referenced cooking exception and the canonical rule stays `VERIFY`.
- **Proposed fix:** Correct the existing citation in `OPERATIONS` and the CS-021c SDD, and pin the citation in a focused duty-verdict regression. Leave evaluation of individual cooking exceptions for separately reviewed policy work.

### BUG-102 — Auto-logout closes a corrected session using the original clock-in

- **Feature:** F73 · **Priority:** P0 · **Status:** ✅ Done (2026-12-27) — validated resolved by the merged CS-111 auto-logout work; `_OPEN_STINTS` excludes a clock-in with a `corrected_from` replacement and caps from the effective 22:15 → 06:15. No production change needed; added failing-first regression guards (F73.ac43–ac47) in `test/test_cs075_time_entries.py` that fail if the `corrected_from` exclusion is removed. Verified on a disposable seeded PostgreSQL (all 8 offline gates, full suite green). · **Developer:** Claude worker (reproduce+guard) + Claude (verify) · **Found:** Independent CS-111 baseline validation on `bc1f2fd`
- **Observed:** In a disposable PostgreSQL fixture, correcting an open 22:00 clock-in to 22:15 still produced a 06:00 system clock-out when the sweep ran at 06:01. A second sweep at 06:16 skipped the session. The employee lost 15 recorded minutes.
- **Acceptance criteria:** The first sweep leaves the session open. The second inserts one 06:15 system clock-out and one alert linked to the effective clock-in. The recorded session reaches eight hours before any applicable break deduction. Repeating the sweep leaves both counts unchanged. Cover corrections and sweep concurrency under the CS-111 approval protocol.
- **Release dependency:** Validate with CS-111 before closing the correction story.

### BUG-103 — Documented frontend typecheck fails in a fresh checkout

- **Feature:** Manager UI development workflow · **Priority:** P3 · **Status:** Open · **Found:** Independent baseline validation on `bc1f2fd`
- **Observed:** In a clean `coffee_shop/` checkout after `npm ci`, the documented `npx tsc --noEmit` command fails at `app/layout.tsx` with `TS2304: Cannot find name 'LayoutProps'`. Running `npx next typegen` first makes typechecking pass.
- **Acceptance criteria:** A developer and CI can run the documented typecheck from a fresh install with no pre-existing `.next` directory. The command generates the needed route types and still fails on a genuine TypeScript error.

### BUG-104 — A punch correction can move an unpaired break outside its session

- **Feature:** F73 · **Priority:** P0 · **Status:** ✅ Done (2026-12-27) — validated resolved by the merged CS-111 correction-validation work; moving the break-end to 21:45 orphans it into a `missing_clock_in` session so preview returns `422 invalid_punch_order` and approval rejects with totals/audit unchanged, while an unrelated incomplete session still permits a valid edit. No production change needed; added failing-first regression guards (F73.ac48–ac50) that fail if the issue-set check is swapped for an incomplete-count. Verified on a disposable seeded PostgreSQL (all 8 offline gates, full suite green). · **Developer:** Claude worker (reproduce+guard) + Claude (verify) · **Found:** Codex validation of CS-111 at `504566b`
- **Observed:** With a 22:00 clock-in, an unpaired 23:00 break-end and a 06:00 clock-out, preview and approval accepted moving the break-end to 21:45. Comparing the number of incomplete sessions missed the newly orphaned punch.
- **Acceptance criteria:** Preview identifies the invalid order. Approval rejects it and leaves the effective punch, corrections, audit rows and recorded time unchanged. An existing unrelated incomplete session still permits an otherwise valid edit.

### BUG-105 — Manager attendance returns HTTP 500 for a linked punch

- **Feature:** F73 · **Priority:** P0 · **Status:** ✅ Done (2026-12-12) — PR #76 (merged to main); defensive fix: manager attendance board resolves store names to serializable data on the server (no function props across the server→client boundary) + failing-first regression. Verified green (frontend 42/0, lint/tsc, offline gates). Note: the full linked-comparison reproduction depends on CS-111's comparison UI and is verified on that merge. · **Found:** Authenticated desktop and phone validation of CS-111 at `504566b`
- **Observed:** Rendering a linked punch passes a store-name function across the Next.js server-to-client component boundary. The attendance page fails before the manager can review a correction.
- **Acceptance criteria:** The real manager attendance page renders linked punches on desktop and phone. A manager can review without writing, approve once, and see the refreshed result. Stale and interrupted requests recover with the correct recorded state.

### BUG-106 — Other database tests can connect to shared loopback services without an explicit target

- **Feature:** Test isolation · **Priority:** P2 · **Status:** Open · **Found:** BUG-100 development on `bc1f2fd`
- **Observed:** The CS-031 test reached the shared PgBouncer listener when its gateway target was absent. Other test modules, including scheduler inputs, forecast contracts and tenant stamping, contain implicit localhost PostgreSQL targets. Some perform connection checks during import.
- **Acceptance criteria:** Inventory affected test entry points, including collection. With the relevant variables absent or blank, they make zero database connections and gate database cases explicitly. Configured disposable targets still run the cases, and setup failures remain visible. Verify with isolated listening and closed ports.

### BUG-107 — An incomplete break shows a full duration for an unscheduled session

- **Feature:** F73, CS-112 · **Priority:** P0 · **Status:** ✅ Done (2026-12-27) — validated resolved by the merged CS-112 work; `_sessions` marks a session with an unclosed break incomplete and `_session_review` returns `recorded_minutes = None` for incomplete sessions in both the manager board and the employee timesheet, while the day aggregate still sums 480. No production change needed; added a failing-first regression guard (F73.ac51–ac53, both views + closed-break control) that fails if the `not session.incomplete` guard is removed. Verified on a disposable seeded PostgreSQL (all 8 offline gates, full suite green). · **Developer:** Claude worker (reproduce+guard) + Claude (verify) · **Found:** Independent PostgreSQL validation of `9603b5f`
- **Observed:** For an 08:00 clock-in, a 10:00 break-start and a 16:00 clock-out with no break-end, the manager board and employee timesheet both flag the session as incomplete yet report 480 minutes for that session.
- **Acceptance criteria:** Both views return `null` for the incomplete session’s `recorded_minutes` and show its incomplete state. The existing aggregate row still returns 480 minutes for this fixture. Complete sessions keep their calculated durations and review labels.


### BUG-108 — Auto-logout does not close an earlier open shift when an employee works another shift later

- **Feature:** F73 · **Priority:** P1 · **Status:** ✅ Done (2026-12-14) — PR #79 (merged to main); sweep closure now scoped to the same employee and shift (or unlinked punch stream), so a later linked shift's clock-out no longer closes an earlier open shift; two-shift regression closes the first shift at its cap with system clock-out + manager alert, BUG-102 effective-clock-in and CS-111 sweep concurrency preserved, idempotent. F73 acceptance ids added. Verified green (offline gates, seeded attendance suites, CI). · **Found:** CS-111/CS-112 candidate review
- **Observed:** Auto-logout treats a later effective clock-out in another linked shift as closing an earlier shift’s open clock-in. The earlier shift then remains open indefinitely while the board marks it incomplete.
- **Acceptance criteria:** Sweep closure is scoped to the same employee and shift or unlinked punch stream. A two-shift regression closes the first shift at its applicable cap, while BUG-102’s corrected-clock-in behavior remains valid.

### BUG-109 — F73 acceptance identifiers are duplicated across specifications

- **Feature:** F73 · **Priority:** P2 · **Status:** Open · **Found:** CS-111/CS-112 candidate review
- **Observed:** F73.ac11–ac14 appear in both the no-show and time-clock approval specifications, so tagged tests can refer ambiguously to different criteria.
- **Acceptance criteria:** Each F73 acceptance identifier has one definition. Renumber and retag the affected tests. The traceability check fails when a criterion identifier is defined more than once.

### BUG-110 — Time-clock approval documentation points to a missing database test file

- **Feature:** F73 · **Priority:** P2 · **Status:** Open · **Found:** CS-111/CS-112 candidate review
- **Observed:** The time-clock approval test documentation points to `test/test_timeclock_approvals_db.py`, which is absent. Manager selection and auto-logout database cases outside BUG-102 lack the referenced coverage.
- **Acceptance criteria:** Add the referenced PostgreSQL suite for the documented criteria, or update the documentation to point to the existing real-database coverage and track any uncovered behavior separately.

### BUG-111 — Unscheduled clock-in approval routing is enforced only in the UI

- **Feature:** [F73](./FEATURES.md#f73-time--attendance-actuals--no-show) · **Priority:** P1 · **Size:** S · **Status:** ✅ Done (2026-12-17) — PR #82 (merged to main); server-side enforcement now requires and validates an eligible reviewer on an unscheduled clock-in inside the attendance lock, rejecting a missing/ineligible `manager_id` and preserving idempotent replay. Delivered in the CS-115/116/117/BUG-111 parallel batch, independently validated. Residual database defense-in-depth tracked as BUG-119; clock-rollover edge as BUG-118. · **Found:** `/code-review high` of the manager time-clock branch (2026-12-14); confirmed live on `origin/main`
- **Developer:** Claude (implementation/tests), Codex (orchestration/validation/review) · **Started:** 2026-12-17 · **Duration:** Same-day parallel batch; individual time not measured
- **Observed:** The server trusts the client to attach a manager for approval. In `punch()` the approval row is written only when all of `kind == 'clock_in'`, `shift_id IS NULL`, **and** `manager_id is not None` hold. Two gaps follow: (1) a request that omits `manager_id` records a normal unscheduled clock-in with **no `unscheduled_punch_approvals` row at all** — the "requires manager approval" routing the manager picker enforces client-side is skipped entirely; (2) when `manager_id` *is* supplied, the only backend check is the composite FK into `tenant_users (tenant_id, id)`, so the punch can be routed to **any user in the tenant** (another employee's user id, a suspended user), not an eligible/scheduled manager that the picker would ever offer.
- **Audit evidence:** [`api/attendance.py` `punch()` approval insert](./api/attendance.py#L274) — guard `if rows and body.kind == "clock_in" and body.shift_id is None and body.manager_id is not None:`. No role/eligibility validation of `body.manager_id` before the `unscheduled_punch_approvals` insert; no server-side requirement that an unscheduled clock-in carry a reviewer.
- **Impact / risk:** Undermines the approval controls just shipped in CS-111/CS-112. An unscheduled clock-in can permanently evade review (appears to managers only as "No approval record"), and a crafted request can assign a review to a principal who is not a manager, muddying the audit trail and the `decided_by` provenance. Tenant isolation itself is **not** breached (FK is tenant-scoped), so this is an authorization-integrity defect, not a cross-tenant leak.
- **Detailed specifications (acceptance):**
  1. The server, inside the existing attendance lock/transaction, requires an unscheduled clock-in (`kind == 'clock_in'` and `shift_id IS NULL`) to carry a `manager_id`; a missing reviewer is rejected with a specific 4xx and records no punch, or follows an explicitly specified and documented default-routing rule — the behavior must be defined server-side, not left to the client.
  2. A supplied `manager_id` is validated server-side to be an **eligible manager** for the employee's tenant/store context (role = manager and the same eligibility the scheduled-managers picker applies), not merely FK-resolvable; an ineligible or unknown reviewer is rejected with a specific error and writes no approval row.
  3. Scheduled punches (`shift_id` present) and the idempotent replay path (`request_id` re-use) are unchanged; valid flows continue to record exactly one punch and at most one approval row (`ON CONFLICT (tenant_id, time_entry_id) DO NOTHING` preserved).
  4. The existing UI picker behavior and CS-112 status display ("Pending / Approved / Disputed / No approval record") remain correct for both newly guarded and legacy rows.
- **Verification and edge cases:** Gateway/DB tests on a disposable seeded PostgreSQL — unscheduled clock-in with no `manager_id` (rejected or documented default, never a silent no-approval row); `manager_id` of a non-manager tenant user, a suspended manager, and a manager outside the employee's store (each rejected); a valid eligible manager (one approval row); replay of the same `request_id` (no duplicate approval); a scheduled punch (no approval path). Tag assertions `spec: F73.ac#` and allocate new acceptance ids in `docs/sdd-cs075.md`.
- **Dependencies:** CS-112 (approval model + `decided_by`), CS-111 (approval guard). Coordinate with the scheduled-managers eligibility source used by the picker.

### BUG-112 — A failed refresh after a successful availability submit is shown as a submit failure

- **Feature:** [F72](./FEATURES.md#f72-availability--time-off--pto-intake) · **Priority:** P2 · **Size:** XS · **Status:** Open · **Found:** `/code-review high` of the manager time-clock branch (2026-12-14); present in the in-flight availability-approval work, not yet on `main`
- **Developer:** Unassigned · **Started:** — · **Duration:** ~0.5d (est.)
- **Observed:** In the availability submit handler, `submit()` awaits `saveAvailability(...)` (which succeeds and creates the request server-side), sets the "submitted for approval" notice, then calls `setRequests(await readAvailabilityRequests(...))` to refresh the list. Both the save and the refresh are inside the **same `try/catch`**, so if the refresh throws (transient 5xx, or a 401 that `availabilityFetch` converts into a thrown `Error`), the catch sets `error` and overwrites the success notice.
- **Audit evidence:** `coffee_shop/app/(employee)/availability/availability-form.tsx` `submit()` — the post-save `setRequests(await readAvailabilityRequests(...))` shares the catch that renders `error`. (The approval-refresh flow is new on the in-flight branch; `origin/main`'s version of this file does not yet have it.)
- **Impact / risk:** The employee believes the submission failed and resubmits, hitting the one-pending-request `UniqueViolation` (409) and a confusing error for a request that already succeeded. No data corruption; purely a misleading-state / duplicate-attempt UX defect.
- **Detailed specifications (acceptance):**
  1. A successful `saveAvailability` always shows the success/"submitted for approval" state, regardless of whether the follow-up list refresh succeeds.
  2. A refresh failure after a successful save is surfaced as a **non-blocking** secondary notice (e.g. "saved — couldn't refresh the list, reload to see it"), separated from the submit-error channel, so the success state is not clobbered.
  3. A genuine `saveAvailability` failure still shows the submit error and does not show the success state.
  4. An aborted refresh (component unmount / `AbortController`) is ignored and sets no error, consistent with the existing load effect.
- **Verification and edge cases:** Frontend `.mts` tests — save succeeds + refresh rejects (success retained, secondary notice shown, no resubmit prompt); save succeeds + refresh succeeds (list updates, no error); save fails (error shown, no success); refresh aborted (no error). Assert no second `saveAvailability` is issued on the refresh-failure path.
- **Dependencies:** The availability-approval feature currently in flight (same branch); land with or after it.

### BUG-113 — `app.employee_id` session GUC is not cleared when a transaction downgrades from `app_employee` to `app_ro`

- **Feature:** [F68](./FEATURES.md#f68-tenant-isolation--security) · **Priority:** P3 · **Size:** S · **Status:** Open · **Found:** `/code-review high` of the manager time-clock branch (2026-12-14); present in the in-flight work, not yet on `main`
- **Developer:** Unassigned · **Started:** — · **Duration:** ~1d (est.)
- **Observed:** `fetch_employee_schedule` opens its unit of work as `app_employee` (setting `app.employee_id` via a transaction-local `set_config(..., true)`), then, to resolve store names, re-enters `open_session_context(conn, role="app_ro", ...)` on the **same** connection/transaction. `open_session_context` writes `app.employee_id` **only** when `role == 'app_employee'` and never resets it otherwise, so the earlier `SET LOCAL app.employee_id` persists through the `app_ro` phase and for the rest of the unit of work.
- **Audit evidence:** [`api/db.py` `fetch_employee_schedule`](./api/db.py#L127) — mid-transaction `open_session_context(conn, role="app_ro", tenant_id=tenant_id)` after the `app_employee` phase; [`data_access/session.py` `open_session_context`](./data_access/session.py#L62) — sets `app.employee_id` only for `app_employee`, with no reset on other roles.
- **Impact / risk:** Latent, not currently exploitable. The one `app_ro` statement here (stores lookup, scoped by explicit `tenant_id` + `location_id = ANY`) does not read `app.employee_id`, so behavior is correct today. The risk is a trap for future code: any `app_ro` RLS policy or helper that reads `app.employee_id` — now or added later — would silently operate as if scoped to the one employee from the earlier phase, a cross-context scoping leak that no current test would catch.
- **Detailed specifications (acceptance):**
  1. `open_session_context` leaves the session identity consistent with the role it sets: entering a non-`app_employee` role clears any prior `app.employee_id` (e.g. `set_config('app.employee_id', NULL, true)` / reset to empty) rather than leaving a stale value.
  2. The `app_employee` path is unchanged (still sets and validates an integer `employee_id`), and `SET LOCAL` transaction-locality (BUG-025) is preserved — no change to autocommit guarding.
  3. `fetch_employee_schedule` continues to return the same schedule + store names; the store-name resolution runs correctly under `app_ro` with no employee scoping.
  4. A regression test proves that after a role downgrade in one transaction, `current_setting('app.employee_id', true)` is empty/null and any employee-scoped RLS no longer resolves to the prior employee.
- **Verification and edge cases:** DB test on a disposable seeded PostgreSQL — within one transaction: open `app_employee` (employee X), read a GUC-dependent view, downgrade to `app_ro`, assert `app.employee_id` is cleared and an employee-scoped read no longer returns X-only rows; confirm `fetch_employee_schedule` output is unchanged. Consider a defensive assertion in `open_session_context` that role transitions reset identity. Tag `spec: F68.ac#`.
- **Dependencies:** `data_access/session.py` (`open_session_context`) owner; coordinate with the tenant-isolation gate (BUG-022 catalog test) so the new behavior is drift-guarded.

### BUG-114 — Spec traceability ignores frontend behavioral tests

- **Feature:** F6 · **Priority:** P2 · **Size:** S · **Status:** ✅ Done (2026-12-17)
- **Developer:** Claude (implementation/tests), Codex (discovery/validation/review)
- **Found:** Independent Codex review of the CS-115/116/117 batch.
- **Reproduction:** With the CS-117 implementation and its 93 passing Node tests integrated, run `python3 scripts/ci/check_spec_traceability.py --base origin/main` from `coffee-scheduler/`. It reports F31.ac8–ac14 as uncovered although `coffee_shop/test/filters.test.mts` contains their standalone tags.
- **Root cause:** `_test_tags()` scans only `coffee-scheduler/test/test_*.py`. Changed-file checking is also scoped to the scheduler project, excluding the sibling frontend test tree.
- **Impact:** Valid frontend coverage cannot satisfy a completed feature's gate. Dangling or missing frontend tags escape checks, weakening the actual test/spec contract.
- **Acceptance criteria:** F6.ac7: count and validate tags from both supported test trees; reject changed untagged frontend tests; retain Python behavior; exclude unrelated siblings.
- **Verification / edge cases:** Valid frontend coverage, dangling frontend IDs, new and modified untagged `.test.mts` files, deleted files, nested checkout paths, unrelated sibling files, and existing Python regressions. Tests must fail before the fix and pass after it.
- **Release dependency:** Required for truthful batch traceability; fix before marking the batch complete.
- **Completion evidence:** [Independent Codex validation and review](./docs/plans/CS-115-CS-116-CS-117-BUG-111-validation.md); Claude implementation/test-first commits, Codex integrated execution. Merged to main in PR #82.

### BUG-115 — A denied queue refresh retains stale rows and actions

- **Feature:** F30 · **Priority:** P1 · **Size:** XS · **Status:** ✅ Done (2026-12-17)
- **Developer:** Claude (implementation/tests), Codex (discovery/validation/review)
- **Found:** Codex independent review of the CS-116 implementation.
- **Reproduction:** Load a populated queue, complete a decision, then return HTTP 401 or 403 for the post-write list refresh. `useQueue.reload()` sets only `refreshFailed`; its prior `ready` state and actionable rows remain mounted.
- **Root cause:** The reload callback treats authorization denials like transient network errors.
- **Impact:** The UI continues presenting stale restricted data/actions after access denial. Backend authorization remains authoritative, but the page misrepresents the user's current access.
- **Acceptance criteria:** F30.ac10: a denied refresh transitions to the denied state and clears stale rows/actions. A transient refresh failure still retains committed-write success and provides a retry. No write is replayed.
- **Verification / edge cases:** Initial denied load, post-write 401 and 403, successful retry where authorized, transient refresh failure, and preserving a confirmed mutation notice.
- **Release dependency:** Fix before completing CS-116.
- **Completion evidence:** [Independent Codex validation and review](./docs/plans/CS-115-CS-116-CS-117-BUG-111-validation.md); Claude implementation/test-first commits, Codex integrated execution. Merged to main in PR #82.

### BUG-116 — First-mounted client queues bypass tenant and recovery transport

- **Feature:** F70 / F61 · **Priority:** P1 · **Size:** S · **Status:** ✅ Done (2026-12-17)
- **Developer:** Claude (reproduction/implementation/tests), Codex (discovery/validation/review)
- **Found:** Codex review of CS-116 composition with CS-113; independently reproduced by Claude using real `react-dom/client` effects.
- **Reproduction:** Mount `SessionRecoveryBoundary` around `AttendanceQueuePanels` or `ApprovalQueue` at `/t/acme/...`. The child's passive effect sends initial reads to `/api/...` before the parent's passive effect installs the tenant/recovery transport. Four of five real React regression tests fail against the original boundary; the unprefixed-host control passes.
- **Root cause:** React commits child passive effects before parent passive effects. Installing the transport in the parent's `useEffect` is too late for new child mount reads.
- **Impact:** Initial requests can lack the tenant prefix and miss bounded session renewal, displaying access failures despite a valid tenant page.
- **Acceptance criteria:** F70.ac7: install the transport before child passive reads without hiding server-rendered content. StrictMode remount/unmount restores the original fetch. First-read expiry triggers one renewal and one retry.
- **Verification / edge cases:** Prefixed attendance and time-off, unprefixed host, StrictMode remount, cleanup, first-read 401, and server rendering. Interactive browser checks remain separate from the real React effect test.
- **Release dependency:** Fix before completing CS-116.
- **Completion evidence:** [Independent Codex validation and review](./docs/plans/CS-115-CS-116-CS-117-BUG-111-validation.md); Claude implementation/test-first commits, Codex integrated execution. Merged to main in PR #82.

### BUG-117 — Attendance lacks the required blocking-route declaration

- **Feature:** F31 / F30 · **Priority:** P2 · **Size:** XS · **Status:** ✅ Done (2026-12-17)
- **Developer:** Claude (implementation/tests), Codex (runtime reproduction/validation/review)
- **Reproduction:** Run the installed Next 16.4.5 development server and request `/t/demo/attendance?store=999&day=2027-02-29` through the synthetic test gateway. The HTML renders controls, but the server emits the `/attendance` uncached-data/prerender error at `fetchGateway`.
- **Root cause:** The page performs uncached authenticated reads without declaring `instant = false`, unlike its manager layout and the schedule page.
- **Impact:** The framework reports a blocking-prerender contract error on attendance navigation.
- **Acceptance criteria:** The attendance page explicitly allows blocking navigation using the installed Next route contract, preserves uncached authentication/data reads, and no longer emits the reported error. Regression references F31.ac9.
- **Verification / edge cases:** Real Next server rendering of an invalid-filter attendance URL; exported segment configuration test; existing filter and authorization behavior.
- **Release dependency:** Fix before completing CS-117.
- **Completion evidence:** [Independent Codex validation and review](./docs/plans/CS-115-CS-116-CS-117-BUG-111-validation.md); Claude implementation/test-first commits, Codex integrated execution. Merged to main in PR #82.

### BUG-118 — Reviewer validation can use yesterday after a midnight lock wait

- **Feature:** F73 · **Priority:** P1 · **Size:** S · **Status:** ✅ Done (2026-12-17)
- **Developer:** Claude (implementation/tests), Codex (review/validation)
- **Reproduction:** Begin a punch transaction before tenant-local midnight, then let its employee attendance-lock wait finish after midnight. Reviewer eligibility uses transaction-start `now()` while `punched_at` uses later `clock_timestamp()`, selecting a different business date.
- **Root cause:** Eligibility and persistence use different clocks and instants.
- **Impact:** A new-day punch can be assigned to yesterday's reviewer or reject today's eligible reviewer.
- **Acceptance criteria:** F73.ac42: capture one server wall-clock instant after lock/replay; use that exact instant for both tenant-local reviewer eligibility and the recorded unscheduled clock-in. Existing replay, scheduled/non-clock-in behavior, and atomic approval semantics remain intact.
- **Verification / edge cases:** Deterministic post-lock day rollover, same captured instant reaching both queries, real PostgreSQL eligibility at the captured date, no OS clock manipulation, replay, and UTC-offset tenant dates.
- **Release dependency:** Fix before completing BUG-111.
- **Completion evidence:** [Independent Codex validation and review](./docs/plans/CS-115-CS-116-CS-117-BUG-111-validation.md); Claude implementation/test-first commits, Codex integrated execution. Merged to main in PR #82.

### BUG-119 — Direct employee SQL can bypass reviewer eligibility

- **Feature:** F73 / F68 · **Priority:** P2 · **Size:** M · **Status:** Open
- **Developer:** Unassigned · **Started:** — · **Duration:** ~3d (est.)
- **Found:** BUG-111 residual-risk review; independently reproduced by Codex on disposable PostgreSQL 16 using rollback-only synthetic data.
- **Reproduction:** Create a synthetic tenant, punching employee and a tenant user with role `staff`. Enter `open_session_context(..., role="app_employee", employee_id=<self>)`; directly insert an unscheduled clock-in and a pending `unscheduled_punch_approvals` row naming that staff user. Both inserts succeed. Roll back the complete fixture.
- **Root cause:** Migration 0059 grants direct employee INSERT on approval rows, with self/tenant scope and a tenant-user foreign key but no canonical reviewer-eligibility check.
- **Impact:** A compromised or misused direct database role can bypass the gateway's corrected reviewer rule. This is a database defense-in-depth gap; the fixed HTTP punch endpoint rejects the request and tenant isolation remains enforced.
- **Acceptance criteria:** A narrow database write primitive or equivalent constraint enforces eligible reviewer routing, self/tenant ownership, punch association and pending-only creation. Raw employee SQL cannot route to staff/inactive/foreign reviewers. Valid API routing and idempotent replay remain supported. Any migration round-trips without losing approval/audit history.
- **Verification / edge cases:** Test with restricted application roles on a disposable target, valid owner/manager, invalid staff/inactive/unknown/foreign reviewer, forged punch association, duplicate request, and upgrade/downgrade.
- **Dependencies / scope:** Separate schema/grant hardening follow-up to BUG-111; not required for the selected gateway enforcement acceptance. Coordinate with CS-112 audited review-state contracts.
