# Schedule lifecycle — CS-078, CS-077, CS-074, BUG-079 (development plan)

SDD-ready plan for the manager schedule-finalization lifecycle (edit → publish → employees see
it) plus the next employee self-service loop (time-off) and a dependency fix. Build order:
**BUG-079 → CS-078 → CS-077 → CS-074** (BUG-079 is independent and unblocks a clean test suite;
CS-078 establishes the versioning/publish/notify foundation that CS-077's post-publish re-version
and CS-074's conflict-routing both build on).

## Locked scope decisions (confirmed with product)

1. **Depth:** full-stack but thin — DB + API + minimal real UI per story (manager draft-edit with
   inline rule errors, a publish button, employee time-off request + manager approval).
2. **CS-078 notify:** in-app via F71 — an idempotent per-employee notification surfaced in the
   employee app; SMS/email deferred to CS-020.
3. **Versioning:** immutable snapshots — each publish writes a read-only `schedule_versions`
   record (incrementing version number) capturing the published assignments; post-publish edits
   create a new version plus a computed diff.
4. **BUG-079:** pin `a2a-sdk` to the compatible version (already `0.3.26` in `requirements.txt`);
   reconcile the environment to the pin and guard against drift.

## Shared architecture (verified in the tree)

- `schedules (tenant_id, schedule_id, location_id, week_start, status, created_at, solver_version)`;
  `status` ∈ `draft|published|superseded|legacy-import` (migration `0026`). `shifts` and
  `shift_assignments` FK to the schedule. `agents/scheduler/persist.py::persist_schedule` already
  supersedes a prior schedule for the same `(location, week)` on write.
- Employees read published schedules through the CS-071 `SECURITY DEFINER`
  `employee_published_schedule()` (soft-delete filtered since BUG-078). **CS-072 is the consumer;
  CS-078's version model must keep exactly one live published schedule per `(location, week)` so
  that function keeps returning the right one.**
- Legality lives in `compliance/engine.py::judge(snapshot, proposal)` / `evaluate(...)`, adapted
  for per-assignment metrics by `agents/scheduler/constraints.py::legality_from_compliance`. The
  `Proposal` dataclass already carries `schedule_change`, `shift_id`, `schedule_id`, and the week
  context CS-077 needs.
- `audit_log` (append-only, migration `0012`/`0015`): `(id, tenant_id, actor_id, actor_type ∈
  {tenant_user,saas_admin,system}, action, …)`. Reuse it for publish/edit/approval auditing.
- RLS is tenant-scoped (`app.tenant_id`) for `app_ro`/`app_rw` (managers), with the CS-071
  `app_employee` self-scope axis for employees. New tables follow the same pattern.
- The gateway has **no schedule write endpoints** today (`GET /schedule` is read-only); CS-077/078
  add the first ones, under `require_role('owner','manager')`.

Migrations: **`0030` (CS-078)**, **`0031` (CS-077)**, **`0032` (CS-074)**; BUG-079 needs none.
AC namespaces: **F74** for CS-077/078 (schedule edit/publish), **F72** for CS-074 (continues the
employee-experience feature), **BUG-079.acN** for the fix. Every migration is reversible
(`test_migrations_roundtrip.py`). Every new `.py` file is ruff-clean; new test modules carry a
`__main__` entrypoint (BUG-019 guard) and the DB skip-gate.

---

## BUG-079 — reconcile the `a2a-sdk` pin so the agent tests stop erroring at import

**Root cause:** `requirements.txt:22` pins `a2a-sdk[http-server]==0.3.26` (which exports
`SendMessageSuccessResponse`, used in `agents/a2a_transport.py:17,293`), but the environment has
`a2a-sdk 1.3.1` installed, which removed that symbol. So `test_cs011_*`, `test_cs015_*`, and the
four `test_cs041_observability.BoundaryTests` error at import. `0.3.26` installs cleanly on Python
3.14 (verified via `pip install --dry-run`). Note `agents/demand_forecast/requirements-agent.txt`
also lists `google-adk[a2a]==2.15.1` alongside `a2a-sdk==0.3.26` — check whether google-adk forces
a 1.x transitively; the scheduler test env must resolve to `0.3.26`.

**Fix:**
- Reinstall `a2a-sdk[http-server]==0.3.26` so the environment matches the existing pin; confirm
  `from a2a.types import SendMessageSuccessResponse` imports.
- If google-adk 2.15.1 makes `0.3.26` unsatisfiable in a combined install, record the conflict and
  (a) constrain google-adk to a version compatible with a2a-sdk 0.3.26, or (b) if neither resolves
  on 3.14, escalate — do **not** silently upgrade the pin without adapting `a2a_transport.py`.
- Add a lightweight guard so a future drift fails loudly instead of erroring six tests at import:
  a tiny test asserting `a2a.types.SendMessageSuccessResponse` is importable (skipped behind the
  same optional-dependency gate the a2a tests use), or a CI check that the installed `a2a-sdk`
  version matches the pin.

**Acceptance criteria:**
- **BUG-079.ac1:** with the reconciled environment, `test_cs011_agent_contracts`,
  `test_cs015_schedule_workflow`, and `test_cs041_observability.BoundaryTests` no longer error at
  import (they pass, or skip cleanly behind a documented optional-dependency gate — never error).
- **BUG-079.ac2:** a guard fails loudly if the installed `a2a-sdk` drifts from the pin again.

**Test plan:** run the previously-erroring modules and confirm pass/skip; run the new guard.
**Edge cases:** the optional-dependency gate must distinguish "a2a not installed" (skip) from
"a2a installed but wrong version" (fail the guard).

---

## CS-078 — Schedule publish, versioning & notify (F74)

**Goal:** a manager publishes a draft week; the system writes an immutable version, keeps exactly
one live published schedule per `(location, week)`, refuses to publish an unresolved hard
violation, and notifies each affected employee exactly once.

### Data / migration `0030_cs078_schedule_publish`
- Add to `schedules`: `version int NOT NULL DEFAULT 1`, `published_at timestamptz NULL`,
  `published_by uuid NULL` (FK to `tenant_users`), and a partial unique index guaranteeing **one
  live published schedule per `(tenant_id, location_id, week_start)`**
  (`UNIQUE … WHERE status = 'published'`). Keep the existing `draft|published|superseded` values.
- `CREATE TABLE schedule_versions` — an immutable snapshot per publish:
  `(tenant_id, schedule_id, version int, published_at, published_by, snapshot jsonb NOT NULL,
  diff jsonb NULL, PRIMARY KEY (tenant_id, schedule_id, version))`. `snapshot` is the published
  assignments (employee, shift, station, times, meal-break) as published; `diff` (for versions
  > 1) is the computed change from the prior version. Insert-only (no UPDATE/DELETE grant);
  tenant RLS; FORCE.
- `CREATE TABLE schedule_notifications` — idempotent per-employee publish notifications:
  `(tenant_id, schedule_id, version, employee_id, created_at, read_at NULL,
  UNIQUE (tenant_id, schedule_id, version, employee_id))`. Tenant RLS for managers; add an
  `app_employee` self-scope policy + SELECT/UPDATE(read_at) grant so the employee sees and dismisses
  **their own** notifications (this is the F71 in-app notify surface).
- Reversible downgrade drops the tables, columns, index and policies in order.

### Gateway (`api/`) — `require_role('owner','manager')`
- `POST /schedule/{schedule_id}/publish`: validates the draft is free of **hard** violations
  (reuse the solver's `diagnose_infeasibility` / `legality_from_compliance` over the draft's
  assignments; a hard violation → **refuse** with the binding group/rule, not a warning), then in
  one transaction: supersede any current live published schedule for the `(location, week)`, set
  this schedule `published` with an incremented `version`/`published_at`/`published_by`, write the
  `schedule_versions` snapshot (+ diff vs the prior version), insert `schedule_notifications` for
  every affected employee (ON CONFLICT DO NOTHING → idempotent), and append an `audit_log`
  `schedule.publish` row. Re-publishing an identical state is a no-op beyond a new version only if
  something changed.
- `GET /schedule/{schedule_id}/versions` and `GET /schedule/versions/{version}` (manager) to read
  the version history/diff.
- Employee notify surface (self-scoped, `app_employee`): `GET /me/notifications` and
  `POST /me/notifications/{id}/read`.

### UI (`coffee_shop/`)
- Manager schedule view (`(manager)/schedule`): a **Publish** action with a pre-publish check
  summary (blocked when a hard violation is present, showing the rule), and a version/history
  panel with the diff.
- Employee app (`(employee)`): a notifications badge/list fed by `/me/notifications`, and the
  my-schedule page surfaces "updated — new version published".

### Acceptance criteria
- **F74.ac1** Publishing a draft transitions it to `published` with `version`, `published_at`,
  `published_by` set and writes an immutable `schedule_versions` snapshot; the snapshot is not
  mutable afterward (no UPDATE/DELETE grant).
- **F74.ac2** Exactly one live published schedule exists per `(location, week)` after publish (the
  prior one is `superseded`); the partial unique index enforces it and CS-072's
  `employee_published_schedule()` returns the new version.
- **F74.ac3** Publishing a week with an unresolved **hard** violation is **refused** (not warned),
  citing the binding group/rule; nothing is published or versioned.
- **F74.ac4** Each affected employee gets exactly one `schedule_notifications` row per published
  version (idempotent: a retry/duplicate publish call does not double-notify).
- **F74.ac5** A post-publish edit (via CS-077) creates a **new** version with a non-empty `diff`
  from the prior version; employees only ever see the latest published version (CS-072).
- **F74.ac6** Every publish writes an `audit_log` row (`actor_type='tenant_user'`,
  `action='schedule.publish'`); migration `0030` round-trips.

### Test plan
- **DB-gated** (`test/test_cs078_publish.py`, self-seeding rollback-only): the publish
  transaction (ac1/ac2), the one-live-published invariant and CS-072 visibility, idempotent
  notify (ac4), immutable snapshot (no grant to mutate), audit row, round-trip.
- **Hard-violation refusal** (`test/test_cs078_publish_gate.py`): a draft with a seeded hard
  violation is refused (ac3), and a clean draft publishes.
- **HTTP**: role matrix (manager/owner publish; staff 403), version/diff endpoints,
  `/me/notifications` self-scope.
- **UI**: publish-blocked vs publish-success, notifications list render.

### Edge cases
- Concurrent publish of the same `(location, week)` → the partial unique index / transaction must
  serialize so only one wins; the loser retries against the new live version.
- Re-publishing with no changes → decide (recommended: new version only when the snapshot differs;
  otherwise a no-op that still records an audit row).
- An employee removed from the new version (was scheduled, now not) → still gets a notification
  that their schedule changed; the old version's snapshot preserves the history.
- Publishing a draft whose week overlaps a DST transition (reuse the CANONICAL_TZ handling).

---

## CS-077 — Schedule draft edit + live F10/F26 re-validation (F74)

**Goal:** a manager hand-edits a **draft** schedule; each edit is re-validated live against F10
legality and F26 coverage; an illegal edit is refused inline with the specific rule cited; the
schedule is never saved invalid; concurrent editors are protected by optimistic concurrency.

### Data / migration `0031_cs077_draft_edit`
- Add `schedules.row_version int NOT NULL DEFAULT 1` (or reuse a `updated_at`/etag) for optimistic
  concurrency on draft edits (distinct from the publish `version`; this guards concurrent draft
  saves). Bump on every draft mutation.
- No new table required if edits mutate `shift_assignments`/`shifts` of the draft schedule
  directly; add the manager grants if missing. Reversible.

### Gateway (`api/`) — `require_role('owner','manager')`, draft only
- `POST /schedule/{schedule_id}/assignments` (add), `DELETE …/assignments/{id}` (remove),
  `PATCH …/assignments/{id}` (move) — each operates only on a `status='draft'` schedule and:
  1. builds a `compliance.Proposal` for the edited assignment (employee, role, span, week context,
     `schedule_change=True`, `shift_id`/`schedule_id`) and calls `judge()`/the
     `legality_from_compliance` path — a **FAIL** refuses the edit (HTTP 4xx) citing the specific
     `rule_id`/reason, and nothing is written;
  2. re-checks F26 coverage for the affected store-hour(s) (reuse the coverage rules the solver
     encodes) — a coverage break is surfaced (decide hard-refuse vs warn per the spec: hard
     constraints refuse, soft coverage warns);
  3. on success, writes the change, bumps `row_version`, and appends an `audit_log` `schedule.edit`
     row.
- **Optimistic concurrency:** each edit carries the caller's `row_version` (If-Match/etag); a stale
  version → 409 Conflict, the edit is rejected, nothing saved.
- The LLM may **explain** (F13) but never edits — no model-write path.

### UI (`coffee_shop/(manager)/schedule`)
- Draft-edit affordances (add/remove/move an assignment) that call the endpoints and render the
  inline rule/coverage error on refusal; the grid shows the draft and its `row_version`; a stale
  save shows the conflict and reloads.

### Acceptance criteria
- **F74.ac7** A manual edit that violates F10 legality is **refused** inline with the specific
  `rule_id`/reason; the draft is not saved invalid.
- **F74.ac8** Edits operate only on a `draft` schedule; editing a `published`/`superseded`
  schedule is refused (post-publish changes go through a new draft → CS-078 re-publish).
- **F74.ac9** A legal edit is saved, bumps `row_version`, and is audited; coverage impact (F26) is
  surfaced per the hard-refuse/soft-warn rule.
- **F74.ac10** Optimistic concurrency: a save against a stale `row_version` returns 409 and changes
  nothing; a fresh save succeeds.
- **F74.ac11** Migration `0031` round-trips.

### Test plan
- **DB-gated** (`test/test_cs077_draft_edit.py`): legal edit persists + audits (ac9); illegal edit
  refused with rule cited, nothing written (ac7); published-schedule edit refused (ac8); stale
  `row_version` → 409 (ac10); round-trip (ac11).
- **Legality reuse** (`test/test_cs077_edit_legality.py`, offline where possible): a minor-rule
  violating edit (e.g., a minor past the F10 time cap) is refused and names the rule, reusing the
  `compliance.judge` path.
- **HTTP**: add/remove/move happy + refusal + 409 + role matrix.
- **UI**: inline-error render, stale-save conflict reload.

### Edge cases
- An edit that is individually legal but breaks crew coverage (F26) for the hour → decide/document
  (hard crew minima refuse; soft utilisation warns).
- Moving an assignment across the DST boundary (reuse the CS-092 elapsed-minute handling).
- Editing while another manager publishes the same draft → the publish supersedes; the editor's
  next save hits 409.

---

## CS-074 — Time-off / PTO request & approval workflow (F72)

**Goal:** an employee requests leave; a manager approves/denies with an auditable trail; an
approved request removes the employee from that day for future generation (hard), and a request
that collides with an already-published shift surfaces the conflict and routes through CS-078
re-publish rather than silently dropping the shift.

### Data / migration `0032_cs074_time_off`
- `CREATE TABLE time_off_requests`:
  `(tenant_id, id, employee_id, start_date, end_date, reason text NULL,
  status text NOT NULL CHECK (status IN ('requested','approved','denied','cancelled')) DEFAULT 'requested',
  requested_at, decided_at NULL, decided_by uuid NULL, decision_note text NULL,
  FK (tenant_id, employee_id) → employees)`. An **approved** request may not overlap another
  approved/requested one for the same employee (exclusion over `daterange(start,end,'[]')` +
  `employee_id` using `btree_gist`, scoped to non-terminal statuses) — overlap is **rejected**, not
  double-counted.
- RLS: `app_employee` self-scope for the employee (SELECT own; INSERT a `requested`; UPDATE only to
  `cancelled` while still `requested`); tenant policies for `app_ro`/`app_rw` so managers read all
  and approve/deny. The approval decision (`approved`/`denied`) is a manager-only transition.
- Reversible.

### Solver integration (`agents/scheduler/`)
- `inputs.py`: load **approved** time-off overlapping the target window per employee.
- `constraints.py`: an approved time-off day removes that employee's candidate slots for those
  dates — a **hard** exclusion in a dedicated `time_off` assumption group (so
  `diagnose_infeasibility` names it), composed with the existing availability logic. An employee
  with no approved time-off is unchanged (no regression — reuse the CS-073 fallback pattern and the
  38300 fixture to prove it).

### Gateway + UI
- Employee (`require_employee`, `app_employee`): `POST /me/time-off` (create a `requested`),
  `GET /me/time-off` (own), `POST /me/time-off/{id}/cancel`.
- Manager (`require_role('owner','manager')`): `GET /time-off?status=…`,
  `POST /time-off/{id}/approve`, `POST /time-off/{id}/deny` — each records `decided_by`/`decided_at`
  and an `audit_log` row. **Conflict routing:** approving a request that overlaps an
  already-**published** shift returns a conflict payload naming the affected published shift(s) and
  requires the manager to re-draft/re-publish (CS-078) — it does **not** silently delete the
  published shift.
- UI: employee `(employee)/time-off` request form + list; manager `(manager)` approval queue.

### Acceptance criteria
- **F72.ac7** An employee can create/cancel only their **own** `requested` time-off (self-scoped);
  a manager approves/denies with `decided_by`/`decided_at` recorded and audited.
- **F72.ac8** An approved request overlapping another approved/requested one for the same employee
  is **rejected** (exclusion constraint), not double-counted.
- **F72.ac9** The solver treats an approved time-off day as a hard exclusion for that employee
  (attributed to the `time_off` group by `diagnose_infeasibility`); an employee with no approved
  time-off schedules exactly as before (objective 38300 unchanged).
- **F72.ac10** Approving a request that collides with an already-**published** shift returns a
  conflict naming the shift and routes through re-publish — the published shift is not silently
  dropped.
- **F72.ac11** Migration `0032` round-trips.

### Test plan
- **DB-gated** (`test/test_cs074_time_off.py`): self-scope CRUD (ac7), overlap rejection (ac8),
  manager approve/deny + audit, published-shift conflict routing (ac10), round-trip (ac11).
- **Solver** (`test/test_cs074_time_off_solver.py`, offline capped): approved time-off excludes the
  employee with group attribution (ac9) and no-time-off equals baseline (38300).
- **HTTP**: employee vs manager role matrix; approve/deny; conflict payload.
- **UI**: request form + approval queue round-trip.

### Edge cases
- A time-off request for a past/partially-scheduled week (only future generation is affected; a
  published-week collision routes to re-publish).
- Approve → later cancel: cancelling an approved request frees the day for the next generation.
- A request spanning a store-closed day (no effect) and one spanning multiple weeks.
- Denial then re-request overlapping the denied range (denied is terminal; a new request is allowed
  if it does not overlap an approved/requested one).

---

## Cross-cutting: test execution, QA, and orchestration

- **Environment:** tests run against a real local Postgres in an isolated container (migrate to
  head, seed stores/employees for the gate tests). DB-gated suites self-seed within a rolled-back
  transaction. The full offline suite is run **every cycle** (it catches import-invariant and
  convention-guard regressions that targeted suites miss).
- **Per-story definition of done:** that story's ACs green on the real DB, the CS-068 isolation
  gate and the CS-016/CS-092 solver regression (for CS-074) green, migrations round-trip, the
  BUG-031 lazy-import invariant and the BUG-019 entrypoint guard green, and ruff/UI lint clean.
- **Orchestration roles:** Codex develops code + tests per story; Claude brings up the DB and runs
  the tests to verify (including the full offline suite); on green, commit (logical units) and
  push; Codex flips the Backlog status to Done; Claude QA-reviews the merged code for bugs/edge
  cases and files follow-up stories.
- **Build order:** BUG-079 → CS-078 → CS-077 → CS-074, each its own commit series. CS-078's
  version/notify model is the foundation CS-077 (new version on post-publish edit) and CS-074
  (published-shift conflict routing) depend on.

## CS-114 — Reviewed publication (F74)

Description: Bind publication to the store, week, draft revision and live baseline presented for review.

- **F74.ac12** Preflight identifies the draft revision, store, week and live schedule baseline.
- **F74.ac13** Publish rejects a request without a valid explicit reviewed identity before storage I/O.
- **F74.ac14** A draft revision changed before lock acquisition returns a conflict without publication writes.
- **F74.ac15** A live baseline changed since preflight returns a conflict inside the publication lock.
- **F74.ac16** A conflict disables publication until the refreshed draft has been reviewed again.
- **F74.ac17** Retrying an already published revision returns its existing publication without duplicate snapshots or notices.
- **F74.ac18** Concurrent publications for distinct stores retain independent baseline identities.
- **F74.ac19** The UI submits the revision of the displayed roster rather than a later preflight revision.

Edge / adversarial cases: Two managers edit and publish concurrently; no live baseline becomes a live schedule; the response is lost after commit; a published revision is superseded before retry; roster and preflight reads observe different revisions; invalid, missing or coerced revision fields fail closed.

Cross-references: schedules.row_version (0031), schedule_versions and schedule_notifications (0030), existing tenant-week/store-week publication locks, CS-114. No migration is required because published schedules preserve row_version.

Expected outcome: Employees receive exactly the assignments the manager reviewed.
