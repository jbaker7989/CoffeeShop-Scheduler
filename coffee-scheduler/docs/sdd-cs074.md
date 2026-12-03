# CS-074 — Time-off / PTO request & approval workflow

Employees request leave; managers approve or deny with an auditable trail; the solver honours an
approved request as a hard day off, and an approval that collides with an already-published shift
is surfaced (not silently applied by dropping the shift). Extends F72, continuing after the
availability acceptance criteria (F72.ac1–ac8).

## Public surface

- Migration `0032`: `time_off_requests` (requested→approved/denied/cancelled state machine), a GiST
  exclusion barring overlapping live (requested/approved) requests per employee, self-scoped
  `app_employee` RLS, and a `record_time_off_decision()` definer for the audit trail.
- `agents/scheduler/inputs.py` (`TimeOffPeriod`, approved-leave load) and
  `agents/scheduler/constraints.py` (a dedicated `time_off` hard-exclusion assumption group).
- `api/time_off.py` operations; gateway `/me/time-off` (employee) and `/time-off` (manager)
  endpoints; `/me/time-off` employee UI and `/time-off` manager UI.

## Acceptance criteria

**F72.ac9** — An employee can file, list and cancel only their **own** still-`requested` time-off
(self-scoped by RLS); a manager approves/denies with `decided_by`/`decided_at` recorded and the
decision written to the audit trail via `record_time_off_decision()`.

**F72.ac10** — A new request that overlaps another live (`requested`/`approved`) request for the
same employee is **rejected** by the GiST exclusion, not double-counted; a cancelled/denied request
frees the span.

**F72.ac11** — The solver treats an approved time-off day as a **hard** exclusion for that employee,
attributed to the `time_off` group by `diagnose_infeasibility`; an employee with no approved
time-off schedules exactly as before (the CS-092 objective of 38300 is preserved).

**F72.ac12** — Approving a request that collides with an already-**published** shift returns the
conflicting shift(s) so the manager re-drafts and re-publishes; the published shift is never
silently dropped.

**F72.ac13** — Migration `0032` can be downgraded and reapplied, restoring `time_off_requests`, its
RLS policies, the exclusion constraint, and the decision definer.

| AC | Test |
| --- | --- |
| F72.ac9 | `test_cs074_time_off.py::test_employee_self_scope_crud`, `::test_manager_decides_and_audits` |
| F72.ac10 | `test_cs074_time_off.py::test_overlap_is_rejected` |
| F72.ac11 | `test_cs074_time_off_solver.py::TimeOffSolverTests` |
| F72.ac12 | `test_cs074_time_off.py::test_published_shift_conflict_is_reported_not_dropped` |
| F72.ac13 | `test_migrations_roundtrip.py` (0032 upgrade→downgrade→upgrade) |

## Notes

- The `app_employee` role is granted `UPDATE` to allow the `requested → cancelled` transition; the
  approve/deny transition runs only under `app_rw` (the manager endpoints). The raw grant being
  broader than the intended cancel-only transition is tracked as a defense-in-depth follow-up,
  [[BUG-080]].
- Store-local dates for the published-shift conflict use the tenant timezone, consistent with the
  schedule-publish path.
