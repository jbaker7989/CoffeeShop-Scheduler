# SDD — CS-111 preview and approve the same attendance correction

Story-specific acceptance criteria for [CS-111](../Backlog.md#cs-111--preview-the-attendance-impact-of-a-punch-correction),
layered on F73 (time and attendance) and the [CS-075 specification](./sdd-cs075.md). The
[development plan](./plans/CS-111-CS-112-BUG-100-development-plan.md) owns the design rationale. F73.ac17 and
F73.ac18 are reserved for separate in-flight manager correction-form work, so this story starts at F73.ac19.

## Acceptance criteria

- **F73.ac19** — `POST /attendance/{shift_id}/correct/preview` accepts the correction proposal (employee,
  effective punch, offset-aware time, reason) and returns the original and proposed times in the tenant
  timezone, the punch kind, a date-moved flag, and before/after projections per affected
  `(business_date, location_id)` computed by the board's `calculate_variance`. Each projection reports
  `scheduled_minutes`, `actual_minutes`, `variance_minutes`, `incomplete` and `unscheduled`; a row that does not
  exist is `null`, an unavailable actual or variance is `null`, and a known zero is `0`. A successful preview
  returns a 64-hex `revision`. The preview writes no time entry and no audit row.
- **F73.ac20** — A proposal that adds a new pairing inconsistency to the punch's linked stream is not
  approvable. Preview returns `revision: null` with a `validation` code, and approval returns `422` with the same
  code: `invalid_punch_order` (an end before its start, a reversed or unpaired break, a newly orphaned or
  incomplete session), `break_outside_session`, `zero_duration_session`, or `ambiguous_timestamp_tie` (the
  candidate instant equals another punch in the stream). A rejected approval leaves punches, audit rows and
  recorded minutes unchanged. Repairing an existing incomplete stream without adding an inconsistency is allowed.
- **F73.ac21** — A valid correction that moves a session across tenant-local midnight lists both the original
  and the new business date. Elapsed minutes come from UTC instants across both DST transitions, and repeated
  local wall times remain distinguishable by their UTC offset in the response.
- **F73.ac22** — Approval (`POST /attendance/{shift_id}/correct`) requires the preview `revision`. Without it the
  service returns `428 preview_required`; when the recomputed revision differs (a changed punch in the affected
  rows, an auto-logout punch, a schedule publication, or an altered proposal) it returns `409 attendance_changed`.
  Neither case writes a correction or audit row.
- **F73.ac23** — Approval holds a transaction-scoped attendance lock for the employee, shared with employee punches
  and the auto-logout sweep, plus shared schedule-week locks for the affected weeks that exclude concurrent
  publication. A correction racing another writer for the same employee either serializes behind it and fails
  with `attendance_changed` or completes before it. A concurrent punch for a different employee does not block it.
- **F73.ac24** — Repeating an approval of the same proposal after it committed returns the recorded replacement
  with no second replacement or audit row. A different proposal for an already-corrected punch returns `409
  attendance_changed`. A foreign-tenant or unknown punch returns `404`, and a staff or read-only principal gets
  `403` before any database call.
- **F73.ac25** — The manager correction form requests the server preview on Review, shows the local AM/PM
  before/after time, affected dates and stores, and actual-time and variance changes, and offers Approve only for
  an approvable preview. Approve is disabled while the preview or approval is in flight. A stale approval keeps the
  typed time and reason, drops the previous approval action and asks the manager to review again. An approval
  whose response is lost offers no retry; a status check re-reads the punch through the preview and reports an
  existing replacement as already corrected. The server-rendered board passes only plain data to the client form
  (BUG-105), and after approval the refreshed board shows the corrected punch's previous time, its effective time
  and the reason.

## Edge and adversarial cases

- The 480-minute audit reproduction: moving a 10:00 PM clock-in to 6:15 AM after a 6:00 AM clock-out is rejected
  as `invalid_punch_order` and the original day keeps 480 actual minutes.
- Inconsistencies are compared by punch identity, not by count, so a correction cannot trade an existing
  inconsistency for a new one, such as orphaning a legacy unpaired break (BUG-104).
- A superseded punch is not an effective punch; preview and approval report `attendance_changed`.
- A reused punch identifier from another tenant behaves exactly like an unknown identifier.
- Direct callers of `api.attendance.correct` receive the same validation and revision guard as the HTTP route.

## Rollout contract

- The revision is evidence of what the manager reviewed; it is not an authorization token. Every approval
  recomputes the projection under lock and compares revisions server-side.
- A client that does not send `revision` (including the pre-CS-111 manager form) receives `428 preview_required`
  and must call the preview route first. Deploy the gateway and manager frontend together.
- Error responses for this story use `detail: {"code": <stable code>, "message": <recovery text>}`. Not-found
  and authorization errors keep their existing string detail.
- `public.record_time_entry_correction` is unchanged. A session that calls it directly as `app_rw` bypasses the
  service-level guard; that is the pre-existing grant boundary and no other application caller exists.
