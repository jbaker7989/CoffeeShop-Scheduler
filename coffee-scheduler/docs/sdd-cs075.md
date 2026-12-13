# CS-075 Time and attendance capture

## CS-112 review visibility contract

Description: Managers and staff need to distinguish review decisions from recorded work.
Approval never changes recorded time or implies payability. The existing effective-punch
session boundaries remain authoritative; daily rows retain their current totals and history.

- **F73.ac30** A complete eight-hour unlinked session reports 480 recorded minutes with its own Pending review, Approved, or Disputed label in manager and self-scoped employee views.
- **F73.ac31** Each unscheduled session retains its exact effective clock-in identity and clock-in business date when multiple unscheduled and scheduled sessions share a daily row.
- **F73.ac32** Missing approvals display No approval record, legacy decisions retain an unknown actor, and sessions without a clock-out report null recorded minutes.
- **F73.ac33** Concurrent decisions and lost-response retries produce one pending transition and one atomic audit entry, preserving the first actor and timestamp; opposite retries return a scoped conflict with the stored decision.
- **F73.ac34** Tenant-scoped manager authority and employee self-scope prevent foreign metadata access or forged decisions, including direct employee inserts with decision fields.
- **F73.ac35** Migration 0062 preserves pending and historic states across downgrade and re-upgrade, retains decision evidence in append-only audit, and permits new audited decisions with existing attendance payloads intact.
- **F47.ac1** Migration 0062 round-trips the documented nullable tenant-scoped decision-actor foreign key without erasing historic review or audit rows.

Presentation: attendance totals are labeled Recorded time. Each unscheduled session carries
clock_in_id (nullable), clock_in, clock_out, recorded_minutes (nullable), incomplete,
approval_status (pending/approved/rejected/no_record), review_label, and review_origin
(unlinked/business_date_mismatch). Managers additionally receive approval_id, decided_at,
and decided_by when available. Staff receive only their own session status and explanatory
fields. The designated queue manager remains manager_id, distinct from decided_by.

Edge / adversarial cases: late unrelated clock-outs, repeated unlinked clock-ins, cross-midnight
work, linked work on the wrong business day, duplicate IDs in another tenant, inactive or staff
decision actors, audit failure, same/opposite retries, and unknown/foreign request IDs. Reviews
join by tenant, employee, and the exact clock-in time_entry_id, never employee plus date.

Cross-references: migrations 0034, 0059, 0061 and additive 0062; time_entries,
unscheduled_punch_approvals, tenant_users, audit_log; F73.ac5–ac9 and CS-111 correction preview.
Pause decision writes during cutover; deploy migration 0062 before new gateway code and resume
decision traffic only with the actor-aware gateway. Existing readers and request producers may omit nullable decided_by;
legacy actor identity cannot be reconstructed from manager_id. Roll back gateway code before
downgrading schema; re-upgrade schema before running the current gateway again.

Expected outcome: review state explains every unscheduled session while recorded time is preserved.

- **F73.ac5** A staff member can record a clock-in, clock-out, or break for their published assignment. Repeating the same raw shift punch returns its original row.
- **F73.ac6** Actual time is elapsed time on half-open work intervals minus paired breaks. The tenant-local clock-in date owns all of a session's worked minutes, including overnight and DST transitions.
- **F73.ac7** Managers can query a daily attendance board by store. Each employee, business day, and store row reports scheduled and actual minutes, variance, lateness, early leave, and overtime.
- **F73.ac8** A punch without a matching assignment on its business day is kept and flagged. A punch with no shift has an unknown store and appears on the all-store board.
- **F73.ac9** Owners and managers correct a shift punch by appending a replacement and an audit record atomically. Staff can read only their own punches and cannot change existing rows. Migration 0034 is reversible.

The raw shift key is tenant, employee, shift, and punch kind. Unscheduled punches can repeat a kind and can use a client-generated request UUID for retry protection. An incomplete clock session contributes no worked minutes. Stray, duplicate, and unpaired break markers flag a row as incomplete, and only valid paired breaks deduct time. The board compares completed work with its matched published assignment. Overtime is the positive difference in worked versus scheduled time for each matched shift. For partial days with some completed work, the variance is provisional.

The correction endpoint replaces the time of the selected effective punch within the same shift, employee, and kind. A further correction points to the current replacement, preserving the chain back to the raw punch. Concurrent attempts to replace the same punch conflict. Staff and managers see effective punches in attendance views.

Staff send `kind`, an optional `shift_id`, and an optional `request_id` to `POST /me/punch`. The gateway timestamps the punch. `GET /me/timesheet?week=YYYY-MM-DD` reads seven days starting on the supplied date and defaults to the current tenant-local week. Managers can filter `GET /attendance` by `day` and `store`. `POST /attendance/{shift_id}/correct` takes the employee ID, effective punch ID, new timestamp with UTC offset, and reason.
