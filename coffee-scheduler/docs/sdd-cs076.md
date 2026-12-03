# CS-076 | No-show detection and cover requests

When a published shift assignment has no clock-in after the grace period, attendance opens a
durable cover request for that assignment. A later clock-in resolves it and leaves an audit trail.

## Acceptance criteria

- **F73.ac10** An active published assignment without a clock-in gets one open no-show request
  once the evaluation time is strictly after the shift start plus grace. Owners and managers can
  run evaluation and view cover requests in Attendance.
- **F73.ac11** Repeated or concurrent evaluations emit at most one non-cancelled request per shift
  assignment. Each assignee is evaluated independently.
- **F73.ac12** A clock-in within or exactly at the grace boundary prevents detection. A clock-in
  received after detection resolves the open request as `late_clock_in`. Later evaluations preserve
  the resolved request, and Attendance shows its resolution.
- **F73.ac13** Detection and late resolution write tenant-scoped audit records atomically. Migration
  `0035` rolls back cleanly, and tenant RLS and manager authorization protect the requests.
- **F73.ac14** No-show evaluation suppresses a cover request when the shift begins on a local day with approved leave decided by the evaluation instant.

## Evaluation and scheduling

- The evaluator takes an aware instant and measures grace in elapsed minutes. `NO_SHOW_GRACE_MINUTES`
  defaults to 15 and accepts zero. An invalid setting disables evaluation with a service error.
- Evaluation uses active shifts and assignments on the current published schedule. It matches
  clock-ins by tenant, shift, and employee.
- Evaluation checks for a clock-in recorded on the assignment by the evaluation instant. For an
  already-open request, a subsequent evaluation resolves it when it finds a previously absent
  clock-in, including a backdated punch. The request retains its original detection time.
- The manager list shows up to 200 requests with open requests first and indicates truncation.
- A future n8n schedule can call `POST /attendance/evaluate-no-shows` with authorized manager
  credentials. Scheduler wiring is configuration outside CS-076.

## Cross-references

CS-075 and F73 provide `time_entries`. Cover requests reference `shifts` and `employees` and
provide the durable trigger for F14. CS-068 governs tenant isolation.

**Expected outcome.** Managers can see which assignments need cover and which were resolved by a clock-in.
