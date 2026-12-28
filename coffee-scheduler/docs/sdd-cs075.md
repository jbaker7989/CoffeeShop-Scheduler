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
- **F73.ac43** An unscheduled session with an unclosed break (08:00 clock-in, 10:00 break-start, 16:00 clock-out, no break-end) reports null recorded minutes and an incomplete state on the manager attendance board (BUG-107).
- **F73.ac44** The same unclosed-break session reports null recorded minutes and an incomplete state on the self-scoped employee timesheet, while its daily row keeps the existing 480-minute aggregate (BUG-107).
- **F73.ac45** A complete unscheduled session with a closed break keeps its calculated recorded minutes and review label in both views (BUG-107 control).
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

## CS-111: review and approve the same correction

Description: Managers review the authoritative attendance impact before appending a correction.
The server rejects approvals whose proposal or attendance baseline differs from that review.

- **F73.ac17** A read-only overnight preview projects 480 to 465 actual minutes for a 10:00 PM to 10:15 PM clock-in correction.
- **F73.ac18** An invalid punch sequence cannot be approved.
- **F73.ac19** Preview and committed attendance agree on affected business dates using UTC elapsed minutes.
- **F73.ac20** A concurrent stream writer cannot invalidate an accepted review revision.
- **F73.ac21** Approval requires a revision matching the current proposal and published schedule context.
- **F73.ac22** Only authorized managers can review and append one replacement for an effective punch.

Contract: `POST /attendance/{shift_id}/correct/preview` accepts CorrectionRequest and returns
`original_timestamp`, `proposed_timestamp`, `timezone`, `date_movement`, `validation_message`,
`review_revision`, and `projections`. Each projection contains `day`, `location_id`, `before`,
and `after`; either side can be null for a missing row. Present sides contain scheduled_minutes,
actual_minutes, variance_minutes and incomplete. Null actual/variance means unavailable; zero is
a known zero. Timestamps retain database microseconds and explicit offsets. A successful preview
does not append a punch or audit row. Rejected sequences return `invalid_punch_order` with a readable
recovery message. Unknown/foreign employee-shift-punch combinations return generic not-found.

Rollout: all approval clients, including direct correction-service callers, must supply
`review_revision`. Older clients receive `review_required` and must request a fresh preview before
writing. Revisions bind the normalized proposal (including reason), tenant, employee, shift,
operation, effective punch identities/values, schedule inputs and timezone. They are comparison
values, not authorization credentials. Changed proposals, schedule publication or effective punches
require re-review (`attendance_changed`). Repeated submission discovers the existing replacement
through `GET /attendance/{shift_id}/correct/{punch_id}?employee_id=...`; it cannot create a second
successor. After an ambiguous network failure the browser reads that effective chain before any
subsequent write, preserving typed input and showing the discovered result.

Design: preview uses a repeatable-read read-only snapshot. Approval takes the shared employee
attendance transaction lock before re-reading the full linked stream, then the existing
`schedule-week:{tenant}:{week}` publication locks for affected weeks in sorted order. The employee
lock also covers other shifts contributing to affected employee/date/store rows; unrelated employees
do not share that lock. Employee writes and auto-logout use the same lock before reading. Tenant
timezone is held stable during approval. Correction validation uses the board's `_sessions` pairing
and `_between`/`calculate_variance` projections; a candidate retains logical identity in memory.
New ties, zero-duration sessions, reversed/broken breaks and newly incomplete streams are rejected;
unchanged existing ties preserve capture ordering. Repair of an existing incomplete session is allowed.
The existing append-and-audit definer remains unchanged: repository search found only attendance's
service caller and migration/security tests. Service checks precede that primitive for every caller.
Migration 0063 exposes a boolean `attendance_manager(actor)` check because the existing correction
definer checks active tenant membership while app_ro/app_rw cannot read tenant_users. Preview calls
that read-only check inside its snapshot. A separate app_rw-only `lock_attendance_timezone()` definer
takes a current-tenant row share lock without granting tenant-table UPDATE access. The append
primitive's actor check, grants and signature remain intact. The coordinator reserved 0063 while
parallel CS-112 reserves 0062; reconcile that migration chain when combining the branches.

Edge cases: overnight/midnight movement, both DST transitions, microsecond ties, multiple shifts,
missing versus zero rows, changed target or peer punch, employee close and sweep races, changed
publication, altered proposal, missing revision, foreign tenant, inactive actor, repeated submit and
lost response. Separate-connection races exercise lock waiting and post-lock reads. Sweep selection
must respect effective replacements (overlaps BUG-102); multi-shift sweep closure remains BUG-108.
No-show detection continues to use immutable clock-in evidence; corrections cannot remove that evidence.
Direct approval callers must use a fresh read-committed transaction; repeatable-read/serializable
transactions receive `review_required` because an advisory lock cannot refresh an existing snapshot.

Cross-references: CS-075, CS-111, BUG-102, BUG-108, time_entries, audit_log, published assignments,
schedule publication's tenant-week protocol, manager CorrectionForm.
Expected outcome: the committed manager and employee rows equal the reviewed correction impact.

Validation notes: the initial read-only preview tests reproduced the unchanged 480-minute baseline
before approval. A timeout-recovery regression exposed JavaScript millisecond truncation when comparing
distinct database microseconds; recovery now compares normalized instants at database precision.
The auto-logout change minimally addresses BUG-102 by selecting effective clock-ins and clock-outs
again after the shared writer lock. BUG-108's independent cross-shift sweep closure remains outside
this change. No-show regression coverage confirms approved corrections retain clock-in evidence.

## BUG-108: auto-logout stream boundaries

Description: A later worked shift must not hide an earlier abandoned shift for the same employee.
The sweep pairs effective punches by tenant, employee and shift; NULL shift IDs identify the
unlinked stream. It retains the shared attendance lock and re-reads effective punches after locking.

- **F73.ac23** A later linked shift's effective clock-out does not prevent closure of an earlier open shift at eight elapsed hours from its effective clock-in.
- **F73.ac24** An auto-closed NY stint contains the existing unpaid meal break from hour four through hour four plus thirty minutes.
- **F73.ac25** An auto-closed stint has one manager alert referencing its effective clock-in and generated clock-out.
- **F73.ac26** A completed later shift retains its original punches after the sweep.
- **F73.ac27** A repeated sweep leaves punch and alert counts unchanged.
- **F73.ac28** Linked and unlinked clock-outs cannot close each other's open stints.
- **F73.ac29** A later open shift closes at its own effective clock-in plus eight hours.

Edge cases: corrected earlier clock-ins, completed later shifts, two abandoned shifts, and
unlinked punches on either side of a linked stream. Existing F73.ac20 tests protect post-lock
effective reads and corrected completed sessions (BUG-102 and CS-111).

Cross-references: BUG-108, BUG-102, CS-111, time_entries, auto_logout_alerts, F73.ac20.
Expected outcome: each abandoned attendance stream closes independently and idempotently.

## BUG-102: auto-logout caps a corrected open session from its effective clock-in

Description: an open 10:00 PM clock-in corrected to 10:15 PM under the CS-111 protocol keeps its
original row; the sweep must ignore it and cap the session from the effective replacement.

- **F73.ac43** A sweep at 6:01 AM leaves the corrected open session open and inserts no clock-out or alert.
- **F73.ac44** A sweep at 6:16 AM inserts exactly one system clock-out at 6:15 AM, eight hours after the effective clock-in.
- **F73.ac45** The sweep records exactly one manager alert referencing the effective 10:15 PM clock-in and the generated clock-out.
- **F73.ac46** The recorded session reaches 480 minutes before any meal deduction; a NY tenant reports 450 after the unpaid break.
- **F73.ac47** Repeating the sweep leaves the system clock-out and alert counts unchanged.

Cross-references: BUG-102, CS-111, BUG-108, F73.ac20, F73.ac23–ac27, `api/auto_logout.py`.
Expected outcome: no recorded minutes are lost when a clock-in is corrected before the sweep.

## BUG-111: server-enforced unscheduled clock-in reviewer routing

Description: an unscheduled clock-in (`kind = clock_in`, no `shift_id`) is reviewed by a manager the
employee selects. The server, not the client picker, decides whether that selection is allowed.
Before this fix, an omitted `manager_id` recorded a punch with no approval row, and any tenant user
could be named as reviewer because only the composite tenant foreign key was checked.

- **F73.ac36** A new unscheduled clock-in without a reviewer is rejected with `422 reviewer_required` and writes no punch.
- **F73.ac37** A reviewer outside the canonical eligible-manager source is rejected with `422 reviewer_ineligible` and writes no punch or approval.
- **F73.ac38** A canonical eligible reviewer produces one punch and one pending approval in the same transaction.
- **F73.ac39** Replaying an accepted request ID returns its recorded result without a duplicate punch, approval, or rerouting.
- **F73.ac40** Scheduled punches and unscheduled non-clock-in punches keep their existing contract and need no reviewer.
- **F73.ac41** A failed approval insertion rolls back the new punch.
- **F73.ac42** A new unscheduled clock-in captures one server instant after the lock and replay lookup; reviewer eligibility uses that instant's tenant-local date and the punch records that instant as `punched_at` (BUG-118).

Canonical scope: validation and `GET /me/managers` execute one shared statement,
`api.attendance.ELIGIBLE_REVIEWERS_SQL`, over migration 0061's `list_scheduled_managers(day)` with
the tenant-local date (`employee_schedule_timezone()`) of `COALESCE(%s, clock_timestamp())`: the
punch passes its captured instant and the picker passes NULL, so both read the server wall clock. That definer returns active
`owner`/`manager` tenant users of the current tenant whose linked employee has a non-deleted
assignment to a non-deleted shift starting on that tenant-local date. It does not filter by store,
schedule status, or shift time-of-day; an unlinked punch has no store, so none is inferred from the
request. A store-scoped reviewer policy is a separate story, as is the CS-120 no-approver fallback.
Rejection responses share one code for unknown, foreign-tenant, staff, inactive, unlinked and
unscheduled users so the endpoint does not enumerate tenant users.

Design: `punch()` keeps its order — employee attendance advisory lock, request-ID replay, shift and
employee checks, reviewer validation, then the punch and approval inserts in one savepoint. Replay
precedes validation, so a committed request keeps its recorded routing after availability changes,
and concurrent identical request IDs serialize on the lock. Validation reads the eligible set in the
same transaction immediately before the inserts.

BUG-118 (captured instant): the first BUG-111 version derived the day from transaction-start
`now()` while inserting `punched_at = clock_timestamp()`, so a request that waited on the employee
lock across tenant-local midnight was validated against the previous day yet recorded on the next.
A new unscheduled clock-in now reads `clock_timestamp()` once, through `_server_instant(conn)`,
after the lock, replay lookup and missing-reviewer check; that one value drives eligibility and is
inserted as `punched_at`, leaving no second clock read between them. Scheduled punches, other kinds
and replays capture nothing and keep `punched_at = clock_timestamp()` in the insert. Test seam:
`_server_instant` is the only clock read; the PostgreSQL regression substitutes one second past the
next tenant-local midnight (transaction `now()` and the OS clock unchanged) and separately spies on
the real read to prove the recorded `punched_at` equals the validated instant.

Edge / adversarial cases: missing or malformed reviewer; staff, read-only, inactive, unlinked,
unscheduled (other day or deleted assignment), foreign-tenant and unknown reviewer; zero eligible
managers; UTC+14 tenant whose local day spans two UTC dates; replay after the reviewer is
deactivated or with a different reviewer; four concurrent identical requests; injected approval
insert failure and privilege failure.

Follow-up recommendation (BUG-119, filed separately; out of this batch's scope): `app_employee`
still holds the 0059 INSERT grant on `unscheduled_punch_approvals` (and its 0034 time_entries policy
does not bound `punched_at`), so the database does not enforce reviewer eligibility; the gateway
service is the only authorized writer. Closing that needs a planned migration (for example a definer
that performs the punch and approval together and revoking the direct grant).
Legacy rows without an approval keep the CS-112 `No approval record` label.

CI runs `test/test_bug111_reviewer_db.py` in the Test suite job by setting
`BUG111_DATABASE_INTEGRATION=1` against its disposable service database; local runs still require
the explicit flag and DSN.

Cross-references: BUG-111, BUG-118, BUG-119, CS-111 (attendance lock), CS-112 (approval model), migrations 0059 and
0061, `api/attendance.py` `punch()`, `api/db.py` `fetch_tenant_managers()`, tests
`test/test_bug111_reviewer_routing.py` and `test/test_bug111_reviewer_db.py`.
Expected outcome: every new unscheduled clock-in has exactly one eligible reviewer and approval, or no rows.

## BUG-104: a correction cannot orphan an unpaired break

Description: with a 22:00 clock-in, an unpaired 23:00 break-end and a 06:00 clock-out, moving the
break-end to 21:45 places it before the clock-in, where it becomes its own session without a clock-in.
A comparison of incomplete-session counts saw one incomplete session before and after and accepted it.

- **F73.ac43** Preview of a correction that moves an unpaired break-end before its session's clock-in returns `422 invalid_punch_order` and writes no punch or audit row.
- **F73.ac44** Approval of that correction, even with a matching review revision, returns `422 invalid_punch_order` and leaves effective punches, corrections, audit rows and recorded time unchanged.
- **F73.ac45** An unrelated pre-existing incomplete session in the same stream still permits an otherwise valid correction, which appends one replacement and one audit row.

Design: `_sequence_valid` compares the identities of sequence issues (punch ID plus issue kind:
missing clock-in or clock-out, nested break, missing break start or end) before and after the
correction, rather than counting incomplete sessions. A proposal is rejected when it adds any issue
that the original stream did not have. The moved break-end changes from `missing_break_start` to
`missing_clock_in`, a new issue, so preview and approval both reject it. A stray punch elsewhere keeps
the same issue identity, so it does not block an unrelated edit.

Validation notes: the regression passed on `origin/main` (e1c4e62) without a production change; the
CS-111 issue-set check already covered this defect. Temporarily replacing that check with an
incomplete-session count reproduced the defect: F73.ac43 and F73.ac44 failed and F73.ac45 passed. The tests
stay as a permanent guard.

Cross-references: BUG-104, CS-111, F73.ac18, `api/attendance.py` `_sequence_valid`, tests in
`test/test_cs075_time_entries.py`.
Expected outcome: no approved correction leaves a punch outside the session it belonged to.
