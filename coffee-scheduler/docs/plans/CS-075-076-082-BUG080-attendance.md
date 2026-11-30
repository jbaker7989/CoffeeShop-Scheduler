# Attendance, no-show, credentials & a security fix — CS-075, CS-076, CS-082, BUG-080 (plan)

SDD-ready plan. Build order: **BUG-080 → CS-075 → CS-076 → CS-082** (BUG-080 is a small security
fix closing fresh debt; CS-075 is the actuals foundation CS-076 depends on; CS-082 is an
independent solver change).

## Locked scope decisions (confirmed with product)

1. **Depth:** full-stack but thin — DB + API + minimal real UI per story.
2. **CS-076 cover trigger:** a **durable, idempotent cover-request record** (new table) + audit that
   a future F14/CS-018 will consume — no cover *search* is built yet.
3. **CS-082 enforcement:** a migration **backfills `employee_credentials` from the existing
   `employees.food_protection_cert`** (and minor status) as open-ended rows, then the solver reads
   credential validity on the shift date (expired ⇒ removed, missing ⇒ absent/fail-closed). This is
   faithful to the fail-closed spec **and** leaves existing solves unchanged (backfilled rows are
   open-ended, hence always valid until one actually expires).
4. **CS-075 punches:** employees clock in/out in the `(employee)` app; managers make **audited
   corrections that never overwrite the raw punch**.

## Shared architecture (verified in the tree)

- `shifts (tenant_id, shift_id, schedule_id, location_id, start_at, end_at, role)`; assignments in
  `shift_assignments (tenant_id, shift_id, employee_id, …)`. The **tenant timezone** lives on
  `tenants.timezone` (used by the publish/compliance paths); business-day math is tenant-local and
  half-open — reuse that discipline, never naive wall-clock.
- RLS pattern (CS-073/074): a permissive `tenant_isolation` policy plus a **RESTRICTIVE
  `employee_self_scope` TO app_employee** (`tenant_id = app_current_tenant() AND employee_id =
  app_current_employee()`); FORCE RLS; grants `SELECT` to `app_ro`, `SELECT/INSERT/UPDATE/DELETE`
  to `app_rw`, and the minimal employee grant to `app_employee`. New tenant tables **must** be
  added to the CS-068 isolation-gate allow-list (`test/test_isolation_gate.py`) and their migration
  DB sites registered in `scripts/ci/observability_boundaries.json`.
- Audit: `app_rw` cannot `INSERT audit_log` directly (migration `0014`); a scoped `SECURITY
  DEFINER` function records audit rows (e.g. `record_time_off_decision`, `record_schedule_publish`).
  New audited actions get a similar definer.
- The solver's **FPC coverage** constraint (`agents/scheduler/constraints.py`) requires
  `sum(assignments of employees where employee.food_protection_cert) >= headcount` per store-hour;
  **peak-skill** uses `skill_level == 3`. Minor rules are enforced through the legality/compliance
  path, not directly here.
- Employee-facing UI lives in `coffee_shop/app/(employee)/…`; manager UI in `(manager)/…`.

Migrations: **`0033` (BUG-080)**, **`0034` (CS-075)**, **`0035` (CS-076)**, **`0036` (CS-082)**.
Every migration is reversible. **Each story adds a `docs/sdd-<id>.md` defining its ACs as bold
`**F73.acN**` / `**F77.acN**` tags** so the Spec-ID traceability gate passes (FEATURES.md already
defines F73.ac1–ac4 and F77.ac1–ac3, so these continue after them). New test modules carry a
`__main__` entrypoint (BUG-019 guard) and the DB skip-gate; new `.py` files are ruff-clean; the
BUG-031 lazy-import invariant (`import api.app` must not import `api.db`) is preserved.

---

## BUG-080 — constrain the employee role to cancel-only on time-off (migration `0033`)

**Goal:** an `app_employee` session can *cancel* but never *decide* its own time-off, enforced at
the database, closing the CS-074 defense-in-depth gap.

**Design:** migration `0033_bug080_time_off_cancel` **revokes `UPDATE` on `time_off_requests` from
`app_employee`** and adds a `SECURITY DEFINER` function
`employee_cancel_time_off(p_request_id uuid)` (mirroring `employee_remove_availability`) that sets
`status = 'cancelled'` only `WHERE employee_id = app_current_employee() AND status = 'requested'`,
returning the row (or none). Grant `EXECUTE` to `app_employee`; `REVOKE ALL … FROM PUBLIC`. The
gateway's cancel path calls the function instead of a raw `UPDATE`. `api/time_off.py::cancel_own`
is updated to call the definer. Reversible downgrade restores the grant and drops the function.

**Acceptance criteria** (`docs/sdd-bug080.md` — tag tests `# spec: BUG-080.acN`):
- **BUG-080.ac1** An `app_employee` session cannot `UPDATE` its own request to `approved`/`denied`
  (the grant is gone); a DB-gated test proves a direct `SET status='approved'` is rejected.
- **BUG-080.ac2** The `employee_cancel_time_off()` definer cancels only a still-`requested` row the
  caller owns; cancel still works through the gateway; the manager (`app_rw`) approve/deny path is
  unchanged; migration round-trips.

**Test plan:** extend/add `test/test_cs074_time_off.py` (or `test_bug080_time_off_cancel.py`): the
privilege-denial regression, the definer cancel, the unchanged manager path.
**Edge cases:** cancelling an already-decided request is a no-op/rejected; the definer must not let
an employee cancel another employee's request.

---

## CS-075 — Time & attendance capture (F73)

**Goal:** capture clock-in/out (and break) punches tied to a shift, compute DST-correct actual
hours attributed to the right business day, surface actual-vs-scheduled variance, and let managers
make audited corrections that never overwrite the raw punch.

### Data / migration `0034_cs075_time_entries`
- `CREATE TABLE time_entries`:
  `(tenant_id uuid, employee_id int, id uuid default, shift_id uuid NULL,
  kind text CHECK (kind IN ('clock_in','clock_out','break_start','break_end')),
  punched_at timestamptz NOT NULL, source text CHECK (source IN ('employee','manager','device'))
  DEFAULT 'employee', corrected_from uuid NULL, correction_note text NULL, created_at …,
  PRIMARY KEY (tenant_id, employee_id, id),
  FK (tenant_id, employee_id) → employees, FK (tenant_id, shift_id) → shifts)`.
  **Idempotent punches:** a partial unique index on
  `(tenant_id, employee_id, shift_id, kind) WHERE corrected_from IS NULL` so a duplicate raw clock-in
  for the same shift is a no-op/returns the existing row (unscheduled punches — `shift_id IS NULL` —
  are captured and flagged, never dropped, and are excluded from that uniqueness). A **correction**
  is a NEW row with `corrected_from` pointing at the superseded punch and an audit entry — the raw
  punch row is never updated/deleted.
- RLS: `tenant_isolation` + RESTRICTIVE `employee_self_scope`; grants per the shared pattern.
  Employees may `INSERT` their own `employee`-source punches and `SELECT` their own; managers
  (`app_rw`) read all and insert `manager`-source corrections.
- A `SECURITY DEFINER record_time_entry_correction()` for the audit row (app_rw path).
- Reversible.

### Actual-hours / variance
- `api/attendance.py` (operations): compute **actual worked minutes half-open and DST-correct** by
  pairing clock_in→clock_out (minus paired breaks) using the **tenant timezone**, attributing to the
  business day of the clock-in (reuse the publish/compliance `astimezone(tenant tz)` discipline; a
  midnight-crossing shift lands on the correct day). Expose **actual-vs-scheduled variance** per
  `(employee, day, store)`: scheduled minutes from the published `shifts`/assignment vs actual from
  the paired punches, with lateness/early-leave/overtime deltas. An **unscheduled** punch
  (no `shift_id`, or no scheduled shift that day) is surfaced and flagged, not dropped.

### Gateway + UI
- Employee (`require_employee`, `app_employee`): `POST /me/punch` (clock_in/out, break) — idempotent;
  `GET /me/timesheet?week=…` (own punches + variance).
- Manager (`require_role('owner','manager')`): `GET /attendance?store=&day=` (variance board);
  `POST /attendance/{shift}/correct` (audited correction that writes a new punch row).
- UI: `(employee)/clock` (big clock-in/out button + today's punches) and a timesheet view;
  `(manager)/attendance` variance board with a correction affordance.

### Acceptance criteria (`docs/sdd-cs075.md`, F73.ac5–ac9)
- **F73.ac5** A clock-in/out punch is recorded against the shift and is **idempotent** — a duplicate
  raw clock-in for the same `(employee, shift, kind)` does not create a second punch.
- **F73.ac6** Actual worked hours are computed **half-open and DST-correct** via the tenant timezone;
  a shift crossing midnight or a DST transition attributes its hours to the correct business day and
  real elapsed minutes (not naive wall-clock).
- **F73.ac7** Actual-vs-scheduled variance is queryable per `(employee, day, store)`; lateness/early
  leave/overtime deltas are reported.
- **F73.ac8** An **unscheduled** punch is captured and flagged, never dropped.
- **F73.ac9** A manager correction writes a **new** row referencing the raw punch (`corrected_from`)
  with an audit entry; the original raw punch is never overwritten or deleted. Migration `0034`
  round-trips; RLS self-scope holds.

### Test plan
- DB-gated (`test/test_cs075_time_entries.py`, self-seeding rollback-only): idempotent punch (ac5),
  self-scope RLS, unscheduled-punch capture (ac8), correction immutability + audit (ac9),
  round-trip.
- Offline (`test/test_cs075_hours.py`): the half-open/DST hours + variance math across a
  midnight-crossing and a DST-transition fixture (ac6/ac7) — no DB needed for the pure calculator.
- HTTP: `/me/punch` idempotency + self-scope 403; manager variance + correction role matrix.
- UI: clock-in/out render + timesheet; manager variance board + correct.

### Edge cases
- Clock-out before clock-in, or a missing clock-out (open punch) → variance marks it incomplete,
  never computes negative hours. Double break punches; a break longer than the shift. A punch for a
  shift in another tenant (RLS denies). Overnight shift spanning two business days. DST "spring
  forward" (a 23-hour local day) and "fall back" (25-hour) — elapsed minutes are real.

---

## CS-076 — No-show detection → cover-request trigger (F73)

**Goal:** a scheduled shift with no clock-in by a configurable grace window past start is flagged
no-show; a durable, **idempotent** cover-request is emitted once per shift (F14-ready); a late
clock-in after the flag resolves it with an audit note; everything is audited and feeds reliability
metrics.

### Data / migration `0035_cs076_no_show`
- `CREATE TABLE shift_cover_requests`:
  `(tenant_id, id, shift_id uuid, employee_id int, reason text DEFAULT 'no_show',
  status text CHECK (status IN ('open','resolved','cancelled')) DEFAULT 'open',
  detected_at timestamptz, resolved_at timestamptz NULL, resolution text NULL,
  PRIMARY KEY (tenant_id, id), FK (tenant_id, shift_id) → shifts,
  UNIQUE (tenant_id, shift_id, employee_id) WHERE status <> 'cancelled')` — the partial unique
  index makes the emit **idempotent** (one open/resolved request per shift-assignment). Tenant RLS;
  `app_rw` read/write; `app_ro` read. Audit via a scoped definer. Reversible.
- A configurable **grace window** (minutes) in tenant/scheduler config (env default, e.g. 15).

### Detection (on-demand, cron-wireable)
- `api/no_show.py::evaluate(conn, now)`: for each **published** shift whose
  `start_at + grace < now` with **no `clock_in` punch** for its assignee, insert a
  `shift_cover_requests` row `ON CONFLICT DO NOTHING` (idempotent) and audit `no_show.detected`.
  A **late clock-in** (a `clock_in` punch arriving after a request was opened) flips the request to
  `resolved` with `resolution='late_clock_in'` and an audit note. Exposed via a manager/cron endpoint
  `POST /attendance/evaluate-no-shows` (the n8n cron wiring is config, noted but not built; the
  function is directly unit-testable with an injected `now`).

### UI
- `(manager)/attendance`: a no-show / cover-needed list fed by `shift_cover_requests` with the
  resolution state.

### Acceptance criteria (`docs/sdd-cs076.md`, F73.ac10–ac13)
- **F73.ac10** A published shift with no clock-in by `start + grace` is flagged no-show and a
  cover-request is created.
- **F73.ac11** The cover-request is emitted **exactly once** per shift-assignment (idempotent across
  repeated evaluation runs).
- **F73.ac12** A late clock-in after the flag **resolves** the request with an audit note; a shift
  clocked in within the grace window is never flagged.
- **F73.ac13** No-show detection and resolution are audited; migration `0035` round-trips; RLS holds.

### Test plan
- DB-gated (`test/test_cs076_no_show.py`): detection past grace (ac10), idempotency across two
  evaluate() runs (ac11), within-grace not flagged + late-clock-in resolution (ac12), audit +
  round-trip (ac13). Drives `evaluate(conn, now)` with a fixed `now` and seeded shifts/punches.
- HTTP: the evaluate endpoint role matrix; the cover-needed list.
- UI: no-show list render.

### Edge cases
- A shift the employee clocked in for on time → never flagged. A cancelled/superseded shift →
  excluded. Grace window = 0. Two assignees on one shift (per-assignment requests). Re-running
  evaluate() after resolution does not re-open. A clock-in exactly at `start + grace` (boundary).

---

## CS-082 — Certification & work-permit expiry tracking, fail-closed (F77)

**Goal:** track FPC / minor-work-permit credentials with dated validity; on the shift date an
expired (or missing) required credential removes the employee from the constraint that needs it
(fail-closed), with warnings at 30/7 days — without regressing existing solves.

### Data / migration `0036_cs082_credentials`
- `CREATE TABLE employee_credentials`:
  `(tenant_id, employee_id int, id uuid, credential_type text CHECK (credential_type IN
  ('food_protection','minor_work_permit')), valid_from date NOT NULL, valid_to date NULL,
  document_reference text NULL, created_at …, PRIMARY KEY (tenant_id, employee_id, id),
  FK (tenant_id, employee_id) → employees, CHECK (valid_to IS NULL OR valid_from < valid_to))`,
  with a GiST exclusion barring overlapping validity for the same `(employee, credential_type)`.
  Tenant RLS + RESTRICTIVE `employee_self_scope` (read own); `app_rw` manage; `app_ro`/solver read.
- **Backfill (same migration, data step):** for every employee with
  `food_protection_cert = true`, insert an open-ended (`valid_to = NULL`) `food_protection`
  credential; for every current minor with a permit assumption, insert an open-ended
  `minor_work_permit` (documented; if minor-permit data is unavailable, scope the backfill to FPC
  and note minor-permit enforcement as data-dependent). Open-ended ⇒ always valid ⇒ no solver
  regression. Reversible downgrade drops the table (and, on downgrade, the backfilled rows go with
  it; the boolean is untouched).

### Solver integration (`agents/scheduler/`)
- `inputs.py`: load each employee's credentials (type + validity) into `SolverInputs`.
- `constraints.py`: the **FPC coverage** `fpc_vars` filter changes from
  `employee.food_protection_cert` to `has_valid_credential(employee, 'food_protection', slot.day)`
  — an employee counts toward FPC coverage only with a credential valid (half-open, tenant-local) on
  that date. A **minor** whose `minor_work_permit` is expired on the shift date is excluded from the
  assignments requiring it (via the same date-validity helper, integrated with the minor-eligibility
  path). An employee with a backfilled open-ended credential behaves exactly as the boolean did
  (CS-092 objective 38300 preserved); fail-closed when no valid credential.
- Keep determinism; a NEW `coverage_fpc` behaviour only (no new assumption group needed — the
  existing `coverage_fpc` group still names the infeasibility).

### Gateway + UI
- Manager (`require_role('owner','manager')`): `GET/POST /employees/{id}/credentials` (list/add),
  and a **warnings** feed `GET /credentials/expiring?within=30` reusing the CS-013b waiver-expiry
  warning tiers (30/7 days). Employee read-only `GET /me/credentials`.
- UI: `(manager)` credential admin + an expiring-soon panel; `(employee)` read-only credential list.

### Acceptance criteria (`docs/sdd-cs082.md`, F77.ac4–ac8)
- **F77.ac4** An employee with no **valid** `food_protection` credential on the shift date does not
  count toward FPC coverage (fail-closed); a missing credential is treated as absent, never assumed
  valid.
- **F77.ac5** Validity is **half-open and tenant-local** (mirrors CS-013b): a credential expiring on
  day D is valid through D-exclusive per the half-open convention; boundary tested at a future date.
- **F77.ac6** After the boolean→credential backfill, existing solves are unchanged — the known
  CS-092 objective of 38300 is preserved for an employee set with open-ended backfilled credentials.
- **F77.ac7** An expired `minor_work_permit` removes the minor from the assignments that require it
  (fail-closed), integrated with the minor-eligibility path.
- **F77.ac8** Expiring credentials are surfaced at the 30/7-day tiers; overlapping validity for the
  same `(employee, type)` is rejected; migration `0036` round-trips; RLS self-scope holds.

### Test plan
- DB-gated (`test/test_cs082_credentials.py`): CRUD + RLS self-scope, overlap rejection, the
  expiring-soon tiers, round-trip, and the backfill (every FPC-boolean employee gets an open-ended
  credential).
- Offline solver (`test/test_cs082_credentials_solver.py`, capped): an expired FPC credential drops
  the holder from `coverage_fpc` (infeasibility attributed to `coverage_fpc`); an open-ended
  credential reproduces the 38300 objective (no regression); half-open boundary (ac4–ac7).
- HTTP: credential CRUD role matrix; expiring feed.
- UI: credential admin + expiring panel.

### Edge cases
- An employee with the boolean **and** a later-expired credential (the credential wins on/after its
  end). A credential valid in the future but not yet (not counted today). A minor turning the age
  boundary mid-window interacting with permit validity. An FPC store requirement that becomes
  infeasible because every holder's credential expired — correctly `coverage_fpc`-infeasible and
  explainable.

---

## Cross-cutting: test execution, QA, and orchestration

- **Environment:** tests run against a real local Postgres in an isolated container (migrate to
  head, seed stores/employees for the gate tests). DB-gated suites self-seed within a rolled-back
  transaction. The **full offline suite** is run **every cycle**, plus `test_bug031`, the BUG-019
  guard, the CS-041 observability boundary check, and the CS-068 isolation gate.
- **Traceability:** each story ships its `docs/sdd-<id>.md` defining the ACs as bold `**F73.acN**` /
  `**F77.acN**` tags, and the tests carry matching `# spec:` tags, so the Spec-ID traceability gate
  passes (this bit CS-074; do it up-front here).
- **Per-story definition of done:** that story's ACs green on the real DB, the CS-068 isolation gate
  (new tenant tables registered in its allow-list), the CS-016/CS-092 solver regression (for
  CS-082), migrations round-trip, the observability boundary registration for new migration DB
  sites, and ruff/UI lint clean.
- **Orchestration roles:** Codex develops code + tests per story; Claude brings up the DB and runs
  the tests (incl. the full offline suite) to verify; on green, commit (logical units) and push;
  Codex flips the Backlog status to Done; Claude QA-reviews the merged code for bugs/edge cases and
  files follow-up stories.
- **Build order:** BUG-080 → CS-075 → CS-076 → CS-082.
