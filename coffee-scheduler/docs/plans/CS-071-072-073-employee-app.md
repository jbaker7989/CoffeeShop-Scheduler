# Employee App — CS-071, CS-073, CS-072 (development plan)

Detailed, SDD-ready plan for the first employee-facing slice. Build order is **CS-071 →
CS-073 → CS-072** (CS-071 is the authorization foundation both others depend on; CS-073 and
CS-072 are independent of each other).

## Locked scope decisions (confirmed with product)

1. **Surface:** extend the existing Next.js app `coffee_shop/` (new `(employee)` route group) and
   the existing FastAPI gateway `api/`; reuse CS-061 auth, JWT cookies, and RLS. No separate app.
2. **Depth:** full-stack but thin — DB model + gateway API + a minimal *real* UI per story
   (employee login redirect, my-schedule view, availability form). Functional, not polished.
3. **Test DB:** a real seeded Postgres is available; the DB-gated RLS/integration tests are run
   for real (RLS is the core of CS-071 and cannot be trusted on skips).
4. **CS-072 "published":** read persisted schedules with `schedules.status = 'published'` (that
   value already exists, migration `0026`). No CS-078 versioning/notify lifecycle in this batch.

## Shared architecture: employee identity & self-scoped RLS (the heart of CS-071)

Findings this plan builds on (verified in the tree):

- Auth identities live in `tenant_users` (migration `0010`) with
  `role TEXT CHECK (role IN ('owner','manager','staff','read_only'))`. **The employee role is the
  existing `'staff'` value** — no enum change is needed.
- The roster lives in `employees`, keyed by composite `(tenant_id, employee_id INT)` (migration
  `0001`). Child tables (`shift_assignments`, `employee_*`) FK to that composite key.
- **There is no link between `tenant_users` (login) and `employees` (roster) yet.** This is the
  central new structure.
- RLS today scopes only on the `app.tenant_id` GUC via `app_current_tenant()`. Sessions are opened
  by `data_access/session.py::open_session_context(conn, role, tenant_id)` with
  `_ROLES = {app_ro, app_rw, secrets_rw}`, using `SET LOCAL ROLE` + `set_config('app.tenant_id',…,true)`.
- `schedules.status` vocabulary is `('draft','published','superseded','legacy-import')`.

### Design

- **Link:** add nullable `tenant_users.employee_id INT` with composite FK
  `(tenant_id, employee_id) → employees(tenant_id, employee_id)` and a table CHECK
  `role <> 'staff' OR employee_id IS NOT NULL` (a staff login MUST map to exactly one employee;
  owner/manager/read_only leave it NULL). Unique `(tenant_id, employee_id)` on `tenant_users` so
  one employee maps to at most one login.
- **Second RLS axis:** a new GUC `app.employee_id` and a fail-closed reader
  `app_current_employee()` modelled exactly on `app_current_tenant()` (raises / returns NULL-safe
  so a missing GUC denies, never opens). A new NOLOGIN DB role **`app_employee`** that the app
  login inherits, with `SELECT` (and the minimal `INSERT/UPDATE` for availability, CS-073) on the
  employee-facing tables only.
- **Self-scoped RLS policies** on employee-facing tables for `app_employee`:
  `USING (tenant_id = app_current_tenant() AND employee_id = app_current_employee())`. The existing
  tenant-wide policies for `app_ro`/`app_rw` (manager side) are left intact; the new policies are
  additive and role-scoped so the CS-068 isolation gate still holds.
- **Session opener:** extend `open_session_context` to accept an optional `employee_id` and add
  `app_employee` to `_ROLES`; when `role == 'app_employee'` it also
  `set_config('app.employee_id', <int-as-text>, true)` and asserts `current_user = 'app_employee'`.
  Fail closed: `app_employee` role **requires** a non-null `employee_id`, and a non-employee role
  must not set `app.employee_id`.
- **Gateway principal:** `Principal` gains `employee_id: int | None`, populated from
  `tenant_users.employee_id` at token mint / `/me`. A new dependency `require_employee()` asserts
  `role == 'staff'` and `employee_id is not None`, else 403. Employee endpoints open their DB
  session with `role='app_employee', tenant_id=…, employee_id=principal.employee_id`.

Migrations: **`0027` (CS-071)**, **`0028` (CS-073)**, **`0029` (CS-072 — only if a status/view
helper is needed; otherwise CS-072 is read-only over existing tables)**. Every migration is
reversible (upgrade/downgrade/upgrade round-trips, asserted by `test_migrations_roundtrip.py`).

---

## CS-071 — Employee app shell + `employee` role & self-scoped RLS (F71)

**Goal:** an authenticated `staff` user can reach an employee area that, at the database level,
can only ever read/write **its own** employee-scoped rows, proven by RLS tests, with the manager
isolation guarantees unchanged.

### Data / migration `0027_cs071_employee_identity`
- `ALTER TABLE tenant_users ADD COLUMN employee_id INT NULL`; composite FK to
  `employees(tenant_id, employee_id)`; CHECK `role <> 'staff' OR employee_id IS NOT NULL`; partial
  UNIQUE `(tenant_id, employee_id) WHERE employee_id IS NOT NULL`.
- `CREATE FUNCTION app_current_employee()` (fail-closed, mirrors `app_current_tenant()`).
- `CREATE ROLE app_employee NOLOGIN;` grants: `USAGE` on schema; `SELECT` on `employees`,
  `schedules`, `shifts`, `shift_assignments`, `rule_eval_log` (read path for CS-072), with
  `INSERT/UPDATE/SELECT` on the CS-073 availability table added in `0028`. Grant `app_employee` to
  the app login role(s).
- RLS: `ALTER TABLE … ENABLE ROW LEVEL SECURITY; FORCE`; add per-table `app_employee` policies
  scoping to `(tenant_id, employee_id)`. For tables without a direct `employee_id` (e.g. `shifts`,
  `schedules`), the employee policy scopes via the owning `shift_assignments` (an employee sees a
  shift only if assigned to it) — or CS-072 reads them through a security-definer function; the
  SDD must pick one and justify it (recommended: a `SECURITY DEFINER` function
  `employee_published_schedule(p_employee_id)` that encapsulates the join and is the only grant the
  employee role gets on `schedules`/`shifts`, keeping raw table RLS simple).
- Downgrade drops the policies, role, function, and column in dependency order.

CS-071 uses `employee_published_schedule(integer)` as the employee role's sole read path into
`schedules` and `shifts`. The function checks both GUCs, matches the supplied employee ID to the
session, and returns only published assignments. The direct employee tables use restrictive
policies so the existing permissive tenant policies still require the employee match.

Provision staff with an explicit roster link. If upgrading a database with legacy staff rows,
the staff CHECK enforces new writes immediately and the gateway denies unlinked logins. Once
those rows are linked, validate `tenant_users_staff_employee_check`. Legacy invitations lack a
roster link and their staff redemptions remain pending until staff are provisioned separately.
The roster has no retirement flag. Deactivate the linked `tenant_users` account with
`is_active = false` when retiring an employee. The migration grants `app_employee` to the
default gateway database owner. A separate gateway login also needs that role grant.

### Gateway (`api/`)
- `Principal.employee_id`; mint it into the access token claims and surface via `/me`.
- `require_employee()` dependency (role `staff` + non-null `employee_id` → else 403).
- Extend the DB session helper usage so employee requests run as `app_employee` with both GUCs.
- No employee data endpoints land here beyond `/me` exposing `role`/`employee_id`; the data
  endpoints are CS-072/CS-073.

### UI (`coffee_shop/`)
- New route group `app/(employee)/` with an employee layout and a shell landing page (e.g.
  `app/(employee)/me/page.tsx`) showing the signed-in employee's name/store — enough to prove the
  end-to-end login→employee-area path.
- Post-login redirect by role: `staff` → `/me`, managers → existing `(manager)` area. Route guard:
  a `staff` principal cannot load `(manager)` routes and vice-versa (gateway 403 + UI redirect).

### Acceptance criteria
- **F71.ac1** A `staff` `tenant_user` must carry an `employee_id`; the CHECK rejects a staff row
  with NULL `employee_id`, and the composite FK rejects an `employee_id` from another tenant.
- **F71.ac2** Under `app_employee` with `app.employee_id = E`, a query returns only rows for
  employee `E` within the tenant; rows for another employee in the same tenant are invisible
  (read) and un-writable (write).
- **F71.ac3** `app_employee` with a missing/empty `app.employee_id` GUC returns **zero** rows and
  cannot write (fail-closed), never the whole tenant.
- **F71.ac4** Cross-tenant access under `app_employee` is impossible even with a valid
  `app.employee_id` from another tenant (tenant axis still enforced).
- **F71.ac5** The manager-side `app_ro`/`app_rw` isolation guarantees (CS-068 gate) are unchanged:
  the isolation-gate suite stays green, and the new policies do not widen any manager role.
- **F71.ac6** `require_employee()` returns 403 for a non-staff principal or a staff principal with
  no `employee_id`; a valid staff principal reaches `/me` and sees its own `employee_id`/role.
- **F71.ac7** Migration `0027` round-trips (upgrade→downgrade→upgrade) with no residue.

### Test plan
- **DB-gated RLS** (`test/test_cs071_employee_rls.py`, self-seeding rollback-only): a tenant with
  two employees + two staff logins and one manager; prove ac2/ac3/ac4 for read and write; prove
  the fail-closed empty-GUC case; include a meta-assertion that every employee-facing table has an
  `app_employee` policy (mirrors the CS-068 coverage meta-test).
- **Isolation-gate regression:** run `test/test_isolation_gate.py` / `test_cs068b_http_isolation.py`
  unchanged → green (ac5).
- **HTTP** (`test/test_cs071_employee_gateway.py`): `require_employee` 403/200 matrix, role→route
  binding, token carries `employee_id`.
- **Migration** (`test_migrations_roundtrip.py` extended) → ac7.
- **UI**: a minimal component/route test for the role-based redirect (Vitest/RTL per
  `coffee_shop/` conventions).

### Edge cases to cover
- Staff login whose `employee_id` points at a soft-deleted/retired employee → deny or degrade
  explicitly (decide in SDD; recommended: treat as inactive, 403 at login).
- A `tenant_user` role change manager→staff without setting `employee_id` → blocked by CHECK.
- `employee_id` reuse across tenants (ints are per-tenant) must never collide — FK is composite.
- GUC type confusion: `app.employee_id` must be an integer; a non-integer GUC fails closed.

---

## CS-073 — Availability model & intake (F72)

**Goal:** replace the static `availability_persona` label with real, effective-dated availability
that employees enter and the solver honours, without breaking existing solves.

### Data / migration `0028_cs073_employee_availability`
- `CREATE TABLE employee_availability (tenant_id uuid, employee_id int, id …,
  day_of_week smallint CHECK 0..6, start_minute int CHECK 0..1440, end_minute int CHECK > start,
  is_available boolean NOT NULL DEFAULT true, effective_from date NOT NULL,
  effective_to date NULL, created_at …, PRIMARY KEY …,
  FK (tenant_id, employee_id) → employees)`. Effective-dated like labor rules
  (half-open `[effective_from, effective_to)`); overlapping windows for the same
  `(employee, day_of_week)` on the same effective span are rejected (exclusion/validation).
- RLS: tenant policies for `app_ro`/`app_rw` (managers/solver read all in tenant); `app_employee`
  policy scoped to own `employee_id` with `SELECT/INSERT/UPDATE` so an employee manages only their
  own availability. FORCE RLS.
- Grants extend the `app_employee` grant set from `0027`.
- Downgrade drops the table (and its policies/grants).

### Solver integration (`agents/scheduler/`)
- `inputs.py`: load current-week availability windows per employee (those whose effective span
  covers the target window) into the typed inputs, alongside — not instead of — the existing
  `availability_persona` (kept as a fallback label so an employee with **no** availability rows
  behaves exactly as today; this preserves every existing CS-016 test).
- `constraints.py`: restrict an employee's assignable slots to their available windows
  (intersect each candidate slot's span with the employee's `is_available` windows for that
  weekday). An employee with explicit availability can only be assigned inside it; an
  unavailable window is a hard exclusion in the `shift_rules`/a new `availability` assumption
  group so `diagnose_infeasibility` can name it.
- Determinism preserved: deterministic ordering, integer minute math, no new non-determinism.

### Gateway + UI
- `GET /me/availability` and `PUT /me/availability` (employee, self-scoped via `app_employee`):
  read and replace the employee's availability for a given effective span; validation mirrors the
  DB CHECKs and fails closed on overlaps/invalid minutes.
- Manager read endpoint (optional this batch): `GET /employees/{id}/availability` under
  `require_role('owner','manager')` for visibility.
- UI: `app/(employee)/availability/page.tsx` — a weekly grid form where the employee marks
  available windows per day; submits to `PUT /me/availability`.

### Acceptance criteria
- **F72.ac1** An employee can read and replace **only their own** availability; a cross-employee
  read/write is denied by RLS.
- **F72.ac2** Availability validation rejects `end<=start`, minutes outside `0..1440`, and
  overlapping windows for the same day within an effective span; valid windows persist.
- **F72.ac3** The solver confines an employee with explicit availability to those windows: an
  assignment outside an available window is infeasible and attributed to the availability group by
  `diagnose_infeasibility`.
- **F72.ac4** An employee with **no** availability rows is scheduled exactly as before (persona
  fallback) — the existing CS-016b/CS-016c/CS-092 objective/feasible-set tests are unchanged.
- **F72.ac5** Availability is effective-dated: a window effective next month does not constrain
  this week; the strictest applicable current window wins.
- **F72.ac6** Migration `0028` round-trips.

### Test plan
- **DB-gated**: `test/test_cs073_availability.py` — RLS self-scope (ac1), validation (ac2),
  effective-dating (ac5), round-trip (ac6).
- **Solver (offline, capped)**: `test/test_cs073_availability_solver.py` — a fixture proving ac3
  (infeasible outside window, group attribution) and ac4 (no-availability equals persona
  behaviour; reuse a known CS-092 objective to prove no regression).
- **HTTP**: `GET/PUT /me/availability` happy path + validation 4xx + self-scope 403.
- **UI**: availability form submit/read round-trip test.

### Edge cases
- Overnight availability (window crossing midnight) — decide representation (two windows vs
  `end_minute > 1440`); SDD must state it; default: windows within a day, overnight = two rows.
- Fully-unavailable employee (all `is_available=false`) must not silently become schedulable;
  and must not make the whole tenant solve infeasible — it only removes that employee's slots.
- Availability tighter than the store's open hours, and availability on a store-closed day.
- Effective span with open end (`effective_to IS NULL`) vs a later superseding row.

### CS-073 implementation decisions

- Weekdays run Monday (0) through Sunday (6). Overnight availability uses two rows split at
  midnight. Each row uses local wall-clock minutes with an exclusive end. Adjacent available
  windows can jointly cover a candidate slot.
- The solver evaluates availability on each slot date. If any row is in force for that date,
  the slot must fit within available minutes on its weekday. A pattern with only unavailable
  rows excludes that employee's slots. Dates without a pattern retain the persona behavior.
  The solver creates the `availability` assumption only when a pattern applies in the target window.
- `GET /me/availability` reads the rows active on `effective_from` (defaults to today), or the
  rows intersecting `[effective_from, effective_to)` when both dates are supplied.
  `PUT /me/availability` replaces all windows in that span, preserving earlier and later pieces.
  A null end replaces all dates from the start onward. An empty window list clears explicit
  availability for the span.
- The gateway serializes writes per employee inside the transaction. PostgreSQL rejects windows
  for the same weekday when their minute and date ranges both overlap. A scoped database
  function handles removal during replacement so the employee role needs only direct SELECT,
  INSERT, and UPDATE grants.

---

## CS-072 — My-schedule view (published-only, self-scoped) (F71)

**Goal:** a signed-in employee sees **their own shifts** from **published** schedules, in a weekly
view, with a thin offline cache.

### Gateway (`api/`)
- `GET /me/schedule?week_start=…` under `require_employee()`, opened as `app_employee`. Returns the
  employee's assignments drawn from `schedules.status = 'published'` only (latest published per
  week), via the `SECURITY DEFINER` helper from `0027` (or an RLS-scoped join) so raw-table RLS
  stays simple. Never returns draft/superseded schedules; never another employee's shifts.
- Shape: per-shift store, date, start/end, role, station, meal-break indicator — reusing the
  manager `/schedule` DTO where possible, filtered to the employee.

### UI (`coffee_shop/`)
- `app/(employee)/schedule/page.tsx` (and make `/me` or `/me/schedule` the staff landing): a
  weekly grid of the employee's shifts, reusing the manager grid components where practical.
- **Thin offline cache:** persist the last successful `/me/schedule` payload to `localStorage`
  (keyed by employee+week) and render it when the network fetch fails, with a clear "showing
  cached / last updated …" banner. (No service worker in this batch — that's the "full-featured"
  option, deferred.)

### Acceptance criteria
- **F71.ac8** `GET /me/schedule` returns only the signed-in employee's shifts from **published**
  schedules; draft/superseded/other-employee rows never appear.
- **F71.ac9** A manager/owner principal calling `/me/schedule` is 403 (it is the employee surface);
  a staff principal with no `employee_id` is 403.
- **F71.ac10** Cross-tenant and cross-employee access is impossible (RLS, re-proven here).
- **F71.ac11** With no published schedule for the week, the endpoint returns an empty week (not an
  error, not a draft).
- **F71.ac12** The UI renders the week from a successful fetch, and on a failed fetch falls back to
  the cached payload with the staleness banner; a corrupt/absent cache renders an empty week, never
  throws.

### Test plan
- **DB-gated**: `test/test_cs072_my_schedule.py` — publish two schedules (draft + published) with
  assignments for two employees; prove ac8 (published-only, self), ac10 (cross-scope denial), ac11
  (empty week).
- **HTTP**: role matrix (ac9), week filter, DTO shape.
- **UI**: fetch-success render, fetch-failure→cache fallback, corrupt-cache safety (ac12) with
  `localStorage` mocked (try/catch around every access).

### Edge cases
- A published schedule superseded mid-week → show the currently-published one only.
- An employee assigned to a shift in a tenant they no longer belong to → not shown (RLS).
- Timezone: render in the store/tenant timezone exactly as the manager view does.
- `localStorage` unavailable (private mode) → silent degrade to live-only.

---

## Cross-cutting: test execution, QA, and orchestration

- **Environment:** tests run against a real local Postgres (`docker compose up` db, `alembic
  upgrade head`). DB-gated suites self-seed inside a rolled-back transaction (the established
  pattern); report skips separately and never count a skip as a pass.
- **Lint/CI:** ruff additions-only gate (new `.py` files clean); `coffee_shop/` lint/tsc/tests for
  UI changes.
- **Per-story definition of done:** all of that story's ACs green against the real DB, the
  isolation-gate regression green, migrations round-trip, and ruff/UI lint clean.
- **Orchestration roles (this batch):** Codex develops code + tests per story; Claude brings up the
  DB and executes the tests to verify success; on green, commit (logical units) and push; Codex
  flips the story's Backlog status to Done; Claude QA-reviews the merged code for bugs/edge cases
  and files any follow-up stories in `Backlog.md`.
- **Build order:** CS-071 first (foundation). CS-073 and CS-072 follow (independent); each is its
  own commit series / PR.
