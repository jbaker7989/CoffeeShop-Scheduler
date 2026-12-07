# SDD — time-clock approvals, auto-logout & login password reset

Story-specific SDD for the manager/employee time-clock and login work layered on F73 (Time &
attendance) and F61/F70 (auth). Demo-grade; the acceptance criteria below are the behaviours the
tests assert. Full promotion (SDD review, DB-suite coverage of every AC) is tracked as follow-on.

## Acceptance criteria

- **F73.ac11** — Clocking in to an **unscheduled** shift is a guarded request: the punch carries only
  the canonical kind/shift and an optional `manager_id` approver, rejects any other field, and a
  non-UUID approver is refused before any database write.
- **F73.ac12** — An unscheduled clock-in records a single pending approval routed to the chosen
  manager (`unscheduled_punch_approvals`, tenant-isolated: an employee sees only their own, a manager
  decides within their tenant); a manager approves or rejects it exactly once, and re-deciding a
  settled request is a no-op (404).
- **F73.ac13** — The selectable approver list is restricted to active managers/owners **scheduled on
  the clock-in's venue-local day** (`list_scheduled_managers(day)`): a manager with no shift that day
  is not offered.
- **F73.ac14** — An employee clocked in without clocking out is auto-logged-out at the **8-hour** cap:
  the sweep inserts a jurisdiction meal break and a clock-out, all `source = 'system'` (shown as
  "Auto Logout" in reporting), records a manager alert, requires a timezone-aware instant, and is
  idempotent (a closed stint is not reprocessed).
- **F73.ac15** — Password reset from the login screen is enumeration-safe: the request returns a
  generic acknowledgement regardless of whether the account exists, redeeming a valid code sets a new
  Argon2id password (minimum length enforced), and the reset code is never returned in the response
  except under an explicit dev-only flag the production gateway never sets.
- **F73.ac16** — Manager selection lists read the roster ascending by `employee_id` and exclude
  negative ids, so the credentials employee picker defaults to the lowest id and cannot select a
  negative one.

## Tests

- `test/test_timeclock_approvals.py` (offline): request-model contracts (F73.ac11/ac12/ac15) and the
  auto-logout sweep's constants, SQL shape and timezone-awareness guard (F73.ac14).
- End-to-end behaviour (approval create/decide, scheduled-manager filter, the real 8-hour sweep,
  reset through the gateway) was verified against a seeded PostgreSQL + the running gateway; a gated
  DB suite is the promotion follow-on.
