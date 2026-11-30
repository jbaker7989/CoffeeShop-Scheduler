# CS-075 Time and attendance capture

- **F73.ac5** A staff member can record a clock-in, clock-out, or break for their published assignment. Repeating the same raw shift punch returns its original row.
- **F73.ac6** Actual time is elapsed time on half-open work intervals minus paired breaks. The tenant-local clock-in date owns all of a session's worked minutes, including overnight and DST transitions.
- **F73.ac7** Managers can query a daily attendance board by store. Each employee, business day, and store row reports scheduled and actual minutes, variance, lateness, early leave, and overtime.
- **F73.ac8** A punch without a matching assignment on its business day is kept and flagged. A punch with no shift has an unknown store and appears on the all-store board.
- **F73.ac9** Owners and managers correct a shift punch by appending a replacement and an audit record atomically. Staff can read only their own punches and cannot change existing rows. Migration 0034 is reversible.

The raw shift key is tenant, employee, shift, and punch kind. Unscheduled punches can repeat a kind and can use a client-generated request UUID for retry protection. An incomplete clock session contributes no worked minutes. Stray, duplicate, and unpaired break markers flag a row as incomplete, and only valid paired breaks deduct time. The board compares completed work with its matched published assignment. Overtime is the positive difference in worked versus scheduled time for each matched shift. For partial days with some completed work, the variance is provisional.

The correction endpoint replaces the time of the selected effective punch within the same shift, employee, and kind. A further correction points to the current replacement, preserving the chain back to the raw punch. Concurrent attempts to replace the same punch conflict. Staff and managers see effective punches in attendance views.

Staff send `kind`, an optional `shift_id`, and an optional `request_id` to `POST /me/punch`. The gateway timestamps the punch. `GET /me/timesheet?week=YYYY-MM-DD` reads seven days starting on the supplied date and defaults to the current tenant-local week. Managers can filter `GET /attendance` by `day` and `store`. `POST /attendance/{shift_id}/correct` takes the employee ID, effective punch ID, new timestamp with UTC offset, and reason.
