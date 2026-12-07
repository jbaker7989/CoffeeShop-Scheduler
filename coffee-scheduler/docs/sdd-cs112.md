# SDD — CS-112 show approval status alongside recorded unscheduled hours

Story-specific acceptance criteria for
[CS-112](../Backlog.md#cs-112--show-approval-status-alongside-recorded-unscheduled-hours), layered on F73 and the
[time-clock approvals specification](./sdd-timeclock-approvals.md). The
[development plan](./plans/CS-111-CS-112-BUG-100-development-plan.md) owns the design rationale. CS-112 makes the
review state visible. It does not define reviewed totals, payability or export behavior; the attendance and payroll
owners decide those separately, and the existing recorded-minutes contract is unchanged.

## Acceptance criteria

- **F73.ac26** — Every board and timesheet row lists its sessions. An unlinked (no-shift) session carries the review
  of the approval joined on `(tenant_id, employee_id, time_entry_id)` with that session's exact clock-in:
  `pending`, `approved`, `rejected`, or `none` when no approval record exists. A complete eight-hour unscheduled
  session reports 480 recorded minutes in each state, and the row's `actual_minutes` is unchanged by the status.
- **F73.ac27** — Each session keeps its own clock-in identity, business date (from its clock-in), recorded minutes
  and origin: `scheduled`, `unscheduled` (unlinked clock-in) or `off_schedule_day` (linked punch whose business date
  has no matching assignment). Two unscheduled sessions in one row, one crossing midnight, get only their own
  statuses, and only `unscheduled` sessions carry a review.
- **F73.ac28** — An incomplete session reports `recorded_minutes: null`. A decision made before migration 0063
  reports `decided_by: null` and never the designated manager. The employee timesheet returns only the employee's
  own sessions and omits the approval ID and decision actor.
- **F73.ac29** — A manager decision runs through `public.decide_unscheduled_punch_approval`. It updates a pending
  row only, records `status`, `decided_at` and the authenticated `decided_by` together, and appends one
  `unscheduled_punch.decide` audit row in the same transaction. Repeating the same decision returns the recorded
  decision unchanged with `replayed: true`. The opposite decision returns `409 decision_conflict` with the recorded
  status, time and actor. Concurrent decisions produce exactly one transition and one audit row.
- **F73.ac30** — Staff and read-only principals get `403` from the decision route with no database call. A foreign
  or unknown approval ID returns `404`. An inactive or non-manager actor cannot decide. `app_rw` has no direct
  `UPDATE` on `unscheduled_punch_approvals`, and an employee insert cannot set `status`, `decided_at` or
  `decided_by`. An employee cannot read another employee's approval.
- **F73.ac31** — Migration 0063 adds nullable `decided_by` with a `(tenant_id, decided_by) → tenant_users`
  `ON DELETE NO ACTION` foreign key and the audited transition. Upgrade, downgrade and re-upgrade keep historic
  pending and decided rows, their `decided_at` and the decision audit rows readable and tenant-scoped.
- **F73.ac32** — The manager board and employee timesheet label the total **Recorded time** and show each
  unscheduled session's label: Pending review, Approved, Disputed, or No approval record. A decision that returns a
  conflict or no response keeps the queue item until a refresh shows the recorded decision.

## Edge and adversarial cases

- A late unrelated clock-out, a second unscheduled clock-in, or another employee's approval never lends its
  decision to a session; matching by employee and date alone is not used.
- A rejected request leaves the pending queue but remains visible as Disputed on the session.
- Approved and Disputed are review labels only. Neither changes recorded minutes, punches or exports.

## Rollout contract

- Apply migration 0063 before deploying the gateway that calls `decide_unscheduled_punch_approval`. Old gateway code
  updates the table directly and loses that privilege after the migration, so deploy the gateway with it.
- Board and timesheet rows gain a `sessions` array; existing row fields and totals are unchanged for downstream
  consumers. The decision route response adds `decided_by` and `replayed`.
- Downgrading 0063 drops `decided_by` but keeps `decided_at` and the append-only audit rows that name the actor.
