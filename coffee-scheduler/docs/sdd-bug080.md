# BUG-080 Employee time-off permissions

Migration 0033 replaces the employee role's direct time-off update privilege with
a cancellation function scoped to the tenant and employee in the database session.
Employees can file pending requests. Manager decisions use the existing CS-074 path
under `app_rw`.

## Acceptance criteria

- **BUG-080.ac1** PostgreSQL rejects a direct approval or denial update by
  `app_employee`, including for a request owned by the signed-in employee.
- **BUG-080.ac2** The gateway cancels a still-requested row owned by the session's
  tenant and employee through `employee_cancel_time_off(uuid)`. Requests outside
  that scope and requests in terminal states return no row, which the gateway
  reports as HTTP 409 with code `not_cancellable`. Manager approvals and denials
  still succeed. Downgrading to 0032 restores the employee UPDATE grant and removes
  the function. Reapplying 0033 restores the cancellation boundary.
- **BUG-080.ac3** The `app_employee` role can insert a self-scoped request only
  with status `requested` and empty decision fields. PostgreSQL rejects an
  `approved` insert even when both decision timestamp and actor are supplied.
  An `app_rw` manager can still approve a pending request. The downgrade removes
  the employee INSERT policy.

See [the implementation plan](plans/CS-075-076-082-BUG080-attendance.md) and
the [CS-074 time-off specification](sdd-cs074.md).
