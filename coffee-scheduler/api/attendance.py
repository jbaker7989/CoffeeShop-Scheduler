"""Attendance persistence and pure elapsed-time variance calculations."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from .attendance_request import CorrectionRequest, PunchKind, PunchRequest


class AttendanceError(Exception):
    def __init__(self, status: int, detail: str | dict):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class Punch:
    id: UUID
    employee_id: int
    shift_id: UUID | None
    kind: PunchKind
    punched_at: datetime
    location_id: int | None = None
    source: str = "employee"
    corrected_from: UUID | None = None
    correction_note: str | None = None
    created_at: datetime | None = None
    capture_id: UUID | None = None


@dataclass(frozen=True)
class ScheduledShift:
    shift_id: UUID
    employee_id: int
    location_id: int | None
    start_at: datetime
    end_at: datetime


@dataclass
class _Session:
    punches: list[Punch]
    clock_in: datetime | None = None
    clock_out: datetime | None = None
    break_started: datetime | None = None
    break_time: timedelta = timedelta()
    incomplete: bool = False


@dataclass
class Variance:
    employee_id: int
    day: date
    location_id: int | None
    scheduled_minutes: float = 0
    actual_minutes: float | None = None
    variance_minutes: float | None = None
    late_minutes: float = 0
    early_leave_minutes: float = 0
    overtime_minutes: float = 0
    incomplete: bool = False
    unscheduled: bool = False
    punches: list[Punch] = field(default_factory=list)
    sessions: list[dict] = field(default_factory=list)


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Attendance instants must have a timezone")
    return value.astimezone(UTC)


def _minutes(start: datetime, end: datetime) -> float:
    return (_utc(end) - _utc(start)).total_seconds() / 60


def _sessions(punches: list[Punch]) -> Iterator[_Session]:
    # Capture order resolves equal instants, including back-to-back sessions.
    # If capture order is absent, opening edges precede closing edges.
    edge_order = {"clock_in": 0, "break_start": 1, "break_end": 2, "clock_out": 3}
    active = None
    for punch in sorted(punches, key=lambda p: (
        _utc(p.punched_at), _utc(p.created_at or p.punched_at), edge_order[p.kind], p.capture_id or p.id,
    )):
        instant = _utc(punch.punched_at)
        if punch.kind == "clock_in":
            if active is not None:
                active.incomplete = True
                yield active
            active = _Session([punch], clock_in=instant)
        elif active is None:
            yield _Session([punch], incomplete=True)
        else:
            active.punches.append(punch)
            if punch.kind == "clock_out":
                active.clock_out = instant
                active.incomplete |= active.break_started is not None
                yield active
                active = None
            elif punch.kind == "break_start":
                if active.break_started is None:
                    active.break_started = instant
                else:
                    active.incomplete = True
            elif active.break_started is None:
                active.incomplete = True
            else:
                active.break_time += instant - active.break_started
                active.break_started = None
    if active is not None:
        active.incomplete = True
        yield active


def calculate_variance(
    shifts: Iterable[ScheduledShift], punches: Iterable[Punch], timezone: str | ZoneInfo,
    *, reviews: dict | None = None,
) -> list[Variance]:
    """Aggregate scheduled shifts and effective punches by employee, local day and store."""
    zone = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
    rows = {}
    scheduled = {}
    streams = defaultdict(list)

    def get_row(employee, day, location):
        key = (employee, day, location)
        if key not in rows:
            rows[key] = Variance(*key)
        return rows[key]

    for shift in shifts:
        day = _utc(shift.start_at).astimezone(zone).date()
        scheduled[shift.employee_id, shift.shift_id, day] = shift
        row = get_row(shift.employee_id, day, shift.location_id)
        row.scheduled_minutes += _minutes(shift.start_at, shift.end_at)

    for punch in punches:
        streams[punch.employee_id, punch.shift_id].append(punch)

    for (employee, shift_id), stream in streams.items():
        for session in _sessions(stream):
            first = session.punches[0]
            day = _utc(session.clock_in or first.punched_at).astimezone(zone).date()
            shift = scheduled.get((employee, shift_id, day))
            row = get_row(employee, day, shift.location_id if shift else first.location_id)
            row.unscheduled |= shift is None
            row.incomplete |= session.incomplete
            row.punches.extend(session.punches)
            if shift is None:
                row.sessions.append(_session_review(session, shift_id, reviews or {}))
            if session.clock_in is None or session.clock_out is None:
                continue
            worked = (session.clock_out - session.clock_in - session.break_time).total_seconds() / 60
            row.actual_minutes = (row.actual_minutes or 0) + worked
            if shift is not None:
                row.late_minutes += max(0, _minutes(shift.start_at, session.clock_in))
                row.early_leave_minutes += max(0, _minutes(session.clock_out, shift.end_at))
                row.overtime_minutes += max(0, worked - _minutes(shift.start_at, shift.end_at))

    for row in rows.values():
        if row.actual_minutes is not None:
            row.variance_minutes = row.actual_minutes - row.scheduled_minutes
        row.punches.sort(key=lambda p: (_utc(p.punched_at), p.id))
    return sorted(rows.values(), key=lambda row: (
        row.day, row.location_id is None, row.location_id or 0, row.employee_id,
    ))


_REVIEW_LABELS = {
    "pending": "Pending review", "approved": "Approved", "rejected": "Disputed", "no_record": "No approval record",
}


def _session_review(session: _Session, shift_id: UUID | None, reviews: dict) -> dict:
    # Only the opening edge of this effective session can own an approval. Linked
    # work on a different business date never creates an unlinked-punch request.
    first = session.punches[0]
    clock_in_id = first.id if first.kind == "clock_in" else None
    review = reviews.get((first.employee_id, clock_in_id), {}) if shift_id is None else {}
    status = review.get("status", "no_record")
    recorded = None
    if not session.incomplete and session.clock_in is not None and session.clock_out is not None:
        recorded = (session.clock_out - session.clock_in - session.break_time).total_seconds() / 60
    return {
        "clock_in_id": clock_in_id, "clock_in": session.clock_in, "clock_out": session.clock_out,
        "recorded_minutes": recorded, "incomplete": session.incomplete,
        "approval_status": status, "review_label": _REVIEW_LABELS[status],
        "review_origin": "unlinked" if shift_id is None else "business_date_mismatch",
        **{key: value for key, value in review.items() if key != "status"},
    }


# The database adapter is loaded at call time so the calculator can run without
# psycopg or a connection. execute_statement provides the shared CS-041 span.
def _query(conn, statement, params=()):
    from psycopg.rows import dict_row

    from data_access.session import execute_statement

    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(cursor, statement, params).fetchall()


_PUNCH_COLUMNS = "id, employee_id, shift_id, kind, punched_at, source, corrected_from, correction_note, created_at"

# Replacement capture time must not reorder an existing tie. Resolve the immutable
# root's capture identity for every reader while keeping the effective ID public.
_CAPTURE_JOIN = """
    LEFT JOIN LATERAL (
        WITH RECURSIVE ancestry AS (
            SELECT id, corrected_from, created_at FROM time_entries
            WHERE tenant_id = p.tenant_id AND employee_id = p.employee_id AND id = p.id
            UNION ALL
            SELECT parent.id, parent.corrected_from, parent.created_at FROM time_entries parent
            JOIN ancestry child ON parent.id = child.corrected_from
            WHERE parent.tenant_id = p.tenant_id AND parent.employee_id = p.employee_id
        ) SELECT id AS capture_id, created_at FROM ancestry WHERE corrected_from IS NULL
    ) capture ON true
"""
_READ_COLUMNS = ", ".join("p." + name for name in _PUNCH_COLUMNS.split(", ") if name != "created_at")
_READ_COLUMNS += ", capture.created_at, capture.capture_id"


def _timezone(conn, *, employee: bool) -> ZoneInfo:
    statement = (
        "SELECT public.employee_schedule_timezone() AS timezone" if employee
        else "SELECT timezone FROM tenants WHERE id = public.app_current_tenant()"
    )
    rows = _query(conn, statement)
    if not rows or rows[0]["timezone"] is None:
        raise AttendanceError(403, "Attendance is unavailable for this account.")
    try:
        return ZoneInfo(rows[0]["timezone"])
    except (ZoneInfoNotFoundError, ValueError):
        raise AttendanceError(503, "The tenant timezone is unavailable.") from None


def punch(conn, employee_id: int, body: PunchRequest) -> dict:
    """Record a server-timestamped raw punch or return its existing row."""
    from psycopg.errors import InsufficientPrivilege

    lock_attendance(conn, employee_id)
    if body.request_id is not None:
        rows = _query(conn, f"""
            SELECT {_PUNCH_COLUMNS} FROM time_entries
            WHERE tenant_id = public.app_current_tenant() AND employee_id = %s AND id = %s
        """, (employee_id, body.request_id))
        if rows:
            return _replay(rows[0], body)
    if body.shift_id is not None and not _query(conn, """
        SELECT 1 FROM public.employee_published_schedule(%s) WHERE shift_id = %s
    """, (employee_id, body.shift_id)):
        raise AttendanceError(403, "Shift is unavailable for this employee.")
    if not _query(conn, "SELECT 1 FROM employees WHERE employee_id = %s AND deleted_at IS NULL", (employee_id,)):
        raise AttendanceError(403, "Attendance is unavailable for this account.")
    # BUG-118: one post-lock instant drives both the reviewer's day and punched_at. Other punches
    # capture nothing and keep the insert's own clock_timestamp().
    punched_at = None
    if body.kind == "clock_in" and body.shift_id is None:
        punched_at = _require_reviewer(conn, body.manager_id)
    try:
        with conn.transaction():
            rows = _query(conn, f"""
                INSERT INTO time_entries (tenant_id, employee_id, id, shift_id, kind, punched_at)
                VALUES (public.app_current_tenant(), %s, COALESCE(%s, gen_random_uuid()), %s, %s,
                        COALESCE(%s::timestamptz, clock_timestamp()))
                ON CONFLICT DO NOTHING RETURNING {_PUNCH_COLUMNS}
            """, (employee_id, body.request_id, body.shift_id, body.kind, punched_at))
            # Unscheduled clock-in: route the new punch to the validated reviewer in the same savepoint.
            if rows and body.kind == "clock_in" and body.shift_id is None:
                _query(conn, """
                    INSERT INTO unscheduled_punch_approvals
                        (tenant_id, employee_id, time_entry_id, manager_id)
                    VALUES (public.app_current_tenant(), %s, %s, %s)
                    ON CONFLICT (tenant_id, time_entry_id) DO NOTHING
                    RETURNING id
                """, (employee_id, rows[0]["id"], body.manager_id))
    except InsufficientPrivilege:
        raise AttendanceError(403, "Punch is unavailable for this employee.") from None
    if not rows:
        # A separate statement sees the committed winner under READ COMMITTED.
        rows = _query(conn, f"""
            SELECT {_PUNCH_COLUMNS} FROM time_entries
            WHERE tenant_id = public.app_current_tenant() AND employee_id = %s AND (
                id = %s OR (shift_id = %s AND kind = %s AND corrected_from IS NULL)
            )
            ORDER BY (id IS NOT DISTINCT FROM %s) DESC LIMIT 1
        """, (employee_id, body.request_id, body.shift_id, body.kind, body.request_id))
    if not rows:
        raise AttendanceError(409, "Punch could not be recorded. Retry the request.")
    return _replay(rows[0], body)


# BUG-111: the one canonical reviewer source. GET /me/managers lists it and punch() validates
# against it, so the server never accepts a reviewer the picker could not offer. The single
# parameter is the instant whose tenant-local date is evaluated; NULL means the current wall clock
# (the picker), never the transaction start (BUG-118).
ELIGIBLE_REVIEWERS_SQL = """
    SELECT id, email, role FROM public.list_scheduled_managers(
        (COALESCE(%s::timestamptz, clock_timestamp()) AT TIME ZONE public.employee_schedule_timezone())::date
    )
"""


def _server_instant(conn) -> datetime:
    """The one server clock read for a new unscheduled clock-in, taken after the lock and replay."""
    return _query(conn, "SELECT clock_timestamp() AS at")[0]["at"]


def _require_reviewer(conn, manager_id: UUID | None) -> datetime:
    """Validate an unscheduled clock-in's reviewer and return the instant to record as punched_at.

    Unknown, foreign-tenant and ineligible users share one response so tenant users are not enumerated.
    """
    if manager_id is None:
        raise AttendanceError(422, {
            "code": "reviewer_required",
            "message": "Choose a scheduled manager to review this unscheduled clock-in.",
        })
    instant = _server_instant(conn)
    if not _query(conn, f"SELECT 1 FROM ({ELIGIBLE_REVIEWERS_SQL}) eligible WHERE eligible.id = %s",
                  (instant, manager_id)):
        raise AttendanceError(422, {
            "code": "reviewer_ineligible",
            "message": "The selected manager cannot review this clock-in. Choose a manager scheduled today.",
        })
    return instant


def _replay(row: dict, body: PunchRequest) -> dict:
    if row["shift_id"] != body.shift_id or row["kind"] != body.kind or row["corrected_from"] is not None:
        raise AttendanceError(409, "This punch request ID was already used.")
    return row | {"unscheduled": row["shift_id"] is None}


def lock_attendance(conn, employee_id: int) -> None:
    """All application stream writers take this employee-scoped transaction lock first.

    Other shifts can contribute to the same business-day row, so locking only a
    punch or shift would leave a reviewed aggregate vulnerable to a peer write.
    """
    _query(conn, """
        SELECT pg_advisory_xact_lock(hashtextextended(
            'attendance:' || public.app_current_tenant()::text || ':' || %s::text, 0))
    """, (employee_id,))


def _manager(conn, actor: str):
    if not _query(conn, "SELECT public.attendance_manager(%s) AS authorized", (actor,))[0]["authorized"]:
        raise AttendanceError(403, "Correction is unavailable for this account.")


def _effective_stream(conn, employee_id, shift_id):
    return [Punch(**row) for row in _query(conn, f"""
        SELECT {_READ_COLUMNS}, s.location_id FROM time_entries p
        LEFT JOIN shifts s USING (tenant_id, shift_id)
        {_CAPTURE_JOIN}
        WHERE p.tenant_id = public.app_current_tenant() AND p.employee_id = %s AND p.shift_id = %s
          AND NOT EXISTS (SELECT 1 FROM time_entries r
              WHERE r.tenant_id = p.tenant_id AND r.employee_id = p.employee_id AND r.corrected_from = p.id)
    """, (employee_id, shift_id))]


def _sequence_valid(before: list[Punch], after: list[Punch], target: Punch, candidate: datetime):
    def reject():
        raise AttendanceError(422, {
            "code": "invalid_punch_order",
            "message": "Enter a time that keeps clock-in before clock-out and each break paired inside the session. "
                       "New equal timestamps and zero-duration sessions need a different time.",
        })

    # A new tie can change pairing after the append primitive assigns a new capture
    # time/identity. Reject it rather than simulate an ordering we cannot persist.
    if _utc(target.punched_at) != _utc(candidate) and any(
        p.id != target.id and _utc(p.punched_at) == _utc(candidate) for p in before
    ):
        reject()
    original = list(_sessions(before))
    proposed = list(_sessions(after))

    def issues(sessions):
        found = set()
        for session in sessions:
            first = session.punches[0]
            if session.clock_in is None:
                found.add((first.id, "missing_clock_in"))
            if session.clock_out is None and session.clock_in is not None:
                found.add((first.id, "missing_clock_out"))
            opening = None
            for p in session.punches:
                if p.kind == "break_start":
                    if opening is not None:
                        found.add((p.id, "nested_break"))
                    else:
                        opening = p.id
                elif p.kind == "break_end":
                    if opening is None:
                        found.add((p.id, "missing_break_start"))
                    opening = None
            if opening is not None:
                found.add((opening, "missing_break_end"))
        return found

    if not issues(proposed) <= issues(original):
        reject()
    for session in proposed:
        if (session.clock_in is not None and session.clock_out is not None
                and (session.clock_out <= session.clock_in or session.break_time > session.clock_out - session.clock_in)):
            reject()
    # Keep existing pair membership, or repair an incomplete stream. Moving a break
    # to a different completed session is not a repair even when both pair cleanly.
    old_pairs = {frozenset(p.id for p in s.punches) for s in original if not s.incomplete}
    new_pairs = {frozenset(p.id for p in s.punches) for s in proposed if not s.incomplete}
    if not old_pairs <= new_pairs:
        reject()


def _review(conn, shift_id, body, *, lock_schedule=False):
    zone = _timezone(conn, employee=False)
    stream = _effective_stream(conn, body.employee_id, shift_id)
    target = next((p for p in stream if p.id == body.punch_id), None)
    if target is None:
        # An old effective ID is distinguishable only within the authorized scope.
        if _query(conn, """
            SELECT 1 FROM time_entries WHERE tenant_id = public.app_current_tenant()
              AND employee_id = %s AND shift_id = %s AND id = %s
        """, (body.employee_id, shift_id, body.punch_id)):
            raise AttendanceError(409, {"code": "attendance_changed", "message": "This punch changed. Reload its effective correction chain and review again."})
        raise AttendanceError(404, "Punch was not found for this shift.")
    candidate = _utc(body.punched_at)
    if not 2 <= candidate.year <= 9998:
        raise AttendanceError(422, {"code": "invalid_punch_order", "message": "Enter a timestamp within the supported attendance dates."})
    proposed = [replace(p, punched_at=candidate) if p.id == target.id else p for p in stream]
    days = {
        _utc(s.clock_in or s.punches[0].punched_at).astimezone(zone).date()
        for punches in (stream, proposed) for s in _sessions(punches)
    }
    scheduled = _query(conn, """
        SELECT start_at FROM shifts WHERE tenant_id = public.app_current_tenant() AND shift_id = %s
    """, (shift_id,))
    days.update(_utc(s["start_at"]).astimezone(zone).date() for s in scheduled)
    if lock_schedule:
        tenant = _query(conn, "SELECT public.app_current_tenant() AS tenant")[0]["tenant"]
        # Publication acquires the tenant-week lock before store/evidence locks.
        # Taking that same first lock covers every store contributing to the row,
        # including a first publication with no existing scheduled inputs.
        weeks = {day - timedelta(days=day.weekday()) for day in days}
        for week in sorted(weeks):
            _query(conn, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                   (f"schedule-week:{tenant}:{week.isoformat()}",))
        # Lock waits can cross a publication. Re-read every input after the wait,
        # and fail closed if its new ownership needs another publication week.
        refreshed = _review(conn, shift_id, body)
        if any(p["day"] - timedelta(days=p["day"].weekday()) not in weeks
               for p in refreshed[0]["projections"]):
            raise AttendanceError(409, {"code": "attendance_changed", "message": "The schedule moved. Review the current correction impact again."})
        return refreshed
    shifts, punches = [], {}
    # Read each affected date, avoiding a potentially years-long date span. _between
    # pulls complete linked sessions and every other assignment contributing to rows.
    for day in sorted(days):
        daily_shifts, daily_punches, _ = _between(conn, day, day + timedelta(days=1), zone, None)
        shifts.extend(s for s in daily_shifts if s.employee_id == body.employee_id)
        punches.update((p.id, p) for p in daily_punches if p.employee_id == body.employee_id)
    punches.update((p.id, p) for p in stream)
    before_punches = list(punches.values())
    after_punches = [replace(p, punched_at=candidate) if p.id == target.id else p for p in before_punches]
    before_rows = {(r.day, r.location_id): r for r in calculate_variance(shifts, before_punches, zone) if r.day in days}
    after_rows = {(r.day, r.location_id): r for r in calculate_variance(shifts, after_punches, zone) if r.day in days}

    def projection(row):
        if row is None:
            return None
        return {"scheduled_minutes": row.scheduled_minutes, "actual_minutes": row.actual_minutes,
                "variance_minutes": row.variance_minutes, "incomplete": row.incomplete}

    tenant = _query(conn, "SELECT public.app_current_tenant() AS tenant")[0]["tenant"]
    baseline = {
        "operation": "attendance.correct", "tenant": tenant, "employee": body.employee_id, "shift": shift_id,
        "punch": target.id, "candidate": candidate, "note": body.note, "timezone": zone.key,
        "punches": sorted((asdict(p) for p in before_punches), key=lambda p: str(p["id"])),
        "shifts": sorted((asdict(s) for s in shifts), key=lambda s: str(s["shift_id"])),
    }

    def encode(value):
        return _utc(value).isoformat() if isinstance(value, datetime) else str(value)

    revision = sha256(json.dumps(baseline, sort_keys=True, default=encode, separators=(",", ":")).encode()).hexdigest()
    result = {
        "original_timestamp": target.punched_at.astimezone(zone), "proposed_timestamp": candidate.astimezone(zone),
        "timezone": zone.key, "review_revision": revision, "validation_message": None,
        "date_movement": any(
            _utc(s.clock_in or s.punches[0].punched_at).astimezone(zone).date()
            != _utc(t.clock_in or t.punches[0].punched_at).astimezone(zone).date()
            for s, t in zip(_sessions(stream), _sessions(proposed), strict=False)
        ),
        "projections": [{"day": day, "location_id": location,
                         "before": projection(before_rows.get((day, location))),
                         "after": projection(after_rows.get((day, location)))}
                        for day, location in sorted(before_rows.keys() | after_rows.keys(),
                                                    key=lambda key: (key[0], key[1] is None, key[1] or 0))],
    }
    return result, stream, proposed, target


def preview_correction(conn, shift_id: UUID, actor: str, body: CorrectionRequest) -> dict:
    _manager(conn, actor)
    result, stream, proposed, target = _review(conn, shift_id, body)
    _sequence_valid(stream, proposed, target, body.punched_at)
    return result


def correction_chain(conn, shift_id: UUID, actor: str, employee_id: int, punch_id: UUID) -> dict:
    """Read the immutable successor chain after an uncertain approval response."""
    _manager(conn, actor)
    rows = _query(conn, f"""
        WITH RECURSIVE chain AS (
            SELECT * FROM time_entries WHERE tenant_id = public.app_current_tenant()
              AND employee_id = %s AND shift_id = %s AND id = %s
            UNION ALL
            SELECT p.* FROM time_entries p JOIN chain c
              ON p.tenant_id = c.tenant_id AND p.employee_id = c.employee_id AND p.corrected_from = c.id
        ) SELECT {_PUNCH_COLUMNS} FROM chain ORDER BY created_at, id
    """, (employee_id, shift_id, punch_id))
    if not rows:
        raise AttendanceError(404, "Punch was not found for this shift.")
    parent_ids = {p["corrected_from"] for p in rows}
    effective = next(p for p in rows if p["id"] not in parent_ids)
    return {"effective_punch": effective, "chain": rows}


def correct(conn, shift_id: UUID, actor: str, body: CorrectionRequest) -> dict:
    from psycopg.errors import InsufficientPrivilege

    try:
        with conn.transaction():
            _manager(conn, actor)
            isolation = _query(conn, "SELECT current_setting('transaction_isolation') AS isolation")[0]["isolation"]
            if isolation != "read committed":
                raise AttendanceError(409, {
                    "code": "review_required",
                    "message": "Approve in a fresh read-committed transaction so attendance can be re-read after locking. Review again.",
                })
            lock_attendance(conn, body.employee_id)
            # Prevent a timezone update from changing business-day ownership mid-write.
            _query(conn, "SELECT public.lock_attendance_timezone()")
            result, stream, proposed, target = _review(conn, shift_id, body, lock_schedule=True)
            if body.review_revision is not None and body.review_revision != result["review_revision"]:
                raise AttendanceError(409, {"code": "attendance_changed", "message": "Attendance or the proposal changed. Review the current impact again."})
            _sequence_valid(stream, proposed, target, body.punched_at)
            if body.review_revision is None:
                raise AttendanceError(409, {"code": "review_required", "message": "Review the current correction impact before approving."})
            rows = _query(conn, f"""
                SELECT {_PUNCH_COLUMNS} FROM public.record_time_entry_correction(%s, %s, %s, %s, %s, %s)
            """, (shift_id, body.employee_id, body.punch_id, body.punched_at, body.note, actor))
    except InsufficientPrivilege:
        raise AttendanceError(403, "Correction is unavailable for this account.") from None
    if rows:
        return rows[0]
    if _query(conn, """
        SELECT 1 FROM time_entries
        WHERE tenant_id = public.app_current_tenant() AND shift_id = %s AND employee_id = %s AND id = %s
    """, (shift_id, body.employee_id, body.punch_id)):
        raise AttendanceError(409, "This punch has already been corrected. Reload attendance and try again.")
    raise AttendanceError(404, "Punch was not found for this shift.")


PUBLISHED_ASSIGNMENTS = """
    SELECT a.tenant_id, sh.shift_id, a.employee_id, sh.location_id, sh.start_at, sh.end_at
    FROM shift_assignments a
    JOIN shifts sh USING (tenant_id, shift_id)
    JOIN schedules s USING (tenant_id, schedule_id)
    WHERE a.tenant_id = public.app_current_tenant()
      AND s.status = 'published' AND s.deleted_at IS NULL
      AND a.deleted_at IS NULL AND sh.deleted_at IS NULL
      AND sh.end_at > sh.start_at
      AND NOT EXISTS (
          SELECT 1 FROM schedules newer
          WHERE newer.tenant_id = s.tenant_id
            AND newer.location_id IS NOT DISTINCT FROM s.location_id
            AND newer.week_start = s.week_start
            AND newer.status = 'published' AND newer.deleted_at IS NULL
            AND (newer.created_at, newer.schedule_id) > (s.created_at, s.schedule_id)
      )
"""

_MANAGER_SHIFTS = f"""
    SELECT shift_id, employee_id, location_id, start_at, end_at
    FROM ({PUBLISHED_ASSIGNMENTS}) published
    WHERE start_at >= %s AND start_at < %s
"""

_EMPLOYEE_SHIFTS = """
    SELECT shift_id, %s AS employee_id, location_id, start_at, end_at
    FROM public.employee_published_schedule(%s)
    WHERE start_at >= %s AND start_at < %s AND end_at > start_at
"""

# Pick linked streams with activity in the requested window, then take their
# complete effective history. For unscheduled streams, extend on either side
# through the session boundaries so an out-of-window close/break is available.
_PUNCH_WINDOW = """
    WITH effective AS NOT MATERIALIZED (
        SELECT p.* FROM time_entries p
        WHERE p.tenant_id = public.app_current_tenant()
          AND NOT EXISTS (
              SELECT 1 FROM time_entries replacement
              WHERE replacement.tenant_id = p.tenant_id AND replacement.employee_id = p.employee_id
                AND replacement.corrected_from = p.id
          )
    ), linked AS (
        SELECT DISTINCT employee_id, shift_id FROM effective
        WHERE shift_id IS NOT NULL AND punched_at >= %(start)s AND punched_at < %(end)s
    ), unlinked AS (
        SELECT DISTINCT employee_id FROM effective
        WHERE shift_id IS NULL AND punched_at >= %(start)s AND punched_at < %(end)s
    ), bounds AS (
        SELECT u.employee_id, prior.punched_at AS prior_in, later.punched_at AS next_in
        FROM unlinked u
        LEFT JOIN LATERAL (
            SELECT punched_at FROM effective
            WHERE shift_id IS NULL AND kind = 'clock_in' AND employee_id = u.employee_id
              AND punched_at < %(start)s ORDER BY punched_at DESC LIMIT 1
        ) prior ON true
        LEFT JOIN LATERAL (
            SELECT punched_at FROM effective
            WHERE shift_id IS NULL AND kind = 'clock_in' AND employee_id = u.employee_id
              AND punched_at >= %(end)s ORDER BY punched_at LIMIT 1
        ) later ON true
    ), selected AS (
        SELECT p.* FROM linked l JOIN effective p USING (employee_id, shift_id)
        UNION ALL
        SELECT p.* FROM bounds b JOIN effective p USING (employee_id)
        WHERE p.shift_id IS NULL AND p.punched_at >= COALESCE(b.prior_in, %(start)s)
          AND (b.next_in IS NULL OR p.punched_at <= b.next_in)
    )
"""


def _between(conn, start: date, end: date, zone: ZoneInfo, employee_id: int | None):
    lower = datetime.combine(start, time.min, zone).astimezone(UTC)
    upper = datetime.combine(end, time.min, zone).astimezone(UTC)
    if employee_id is None:
        shifts = _query(conn, _MANAGER_SHIFTS, (lower, upper))
        location_join = "LEFT JOIN shifts s ON (s.tenant_id, s.shift_id) = (p.tenant_id, p.shift_id)"
    else:
        shifts = _query(conn, _EMPLOYEE_SHIFTS, (employee_id, employee_id, lower, upper))
        location_join = "LEFT JOIN public.employee_attendance_shift_locations() s ON s.shift_id = p.shift_id"
    # This scoped join adds metadata in the same bounded window query. Joining
    # only opening edges prevents stray outs and a second clock-in inheriting it.
    decision_fields = ", a.id AS approval_id, a.decided_at, a.decided_by" if employee_id is None else ""
    punches = _query(conn, _PUNCH_WINDOW + f"""
        SELECT {_READ_COLUMNS}, s.location_id, a.status AS review_status {decision_fields}
        FROM selected p {location_join} {_CAPTURE_JOIN}
        LEFT JOIN unscheduled_punch_approvals a
          ON (a.tenant_id, a.employee_id, a.time_entry_id) = (p.tenant_id, p.employee_id, p.id)
          AND p.kind = 'clock_in' AND p.shift_id IS NULL
    """, {"start": lower, "end": upper})
    reviews = {}
    for entry in punches:
        status = entry.pop("review_status")
        decision = {key: entry.pop(key) for key in ("approval_id", "decided_at", "decided_by")
                    if key in entry}
        if status is not None:
            reviews[entry["employee_id"], entry["id"]] = {"status": status, **decision}
        elif employee_id is None and entry["kind"] == "clock_in":
            reviews[entry["employee_id"], entry["id"]] = {"status": "no_record", **decision}
    return [ScheduledShift(**row) for row in shifts], [Punch(**row) for row in punches], reviews


def timesheet(conn, employee_id: int, week: date | None, *, clock: bool = False) -> dict:
    zone = _timezone(conn, employee=True)
    now = datetime.now(UTC)
    today = now.astimezone(zone).date()
    week = week or today - timedelta(days=today.weekday())
    start, end = (today - timedelta(days=1), today + timedelta(days=1)) if clock else (week, week + timedelta(days=7))
    shifts, punches, reviews = _between(conn, start, end, zone, employee_id)
    if clock:
        clock_outs = {p.shift_id: _utc(p.punched_at) for p in punches if p.shift_id and p.kind == "clock_out"}
        open_shifts = {
            p.shift_id for p in punches if p.shift_id and p.kind == "clock_in"
            and (p.shift_id not in clock_outs or clock_outs[p.shift_id] < _utc(p.punched_at))
        }
        return {
            "today": today, "timezone": zone.key,
            "today_punches": sorted(
                (p for p in punches if p.punched_at.astimezone(zone).date() == today),
                key=lambda p: (_utc(p.punched_at), p.id),
            ),
            "shifts": sorted(
                (s for s in shifts if s.start_at.astimezone(zone).date() == today
                 or _utc(s.end_at) > now or s.shift_id in open_shifts),
                key=lambda s: (_utc(s.start_at), s.shift_id),
            ),
        }
    return {
        "timezone": zone.key, "today": today, "week": week,
        "rows": [row for row in calculate_variance(shifts, punches, zone, reviews=reviews) if start <= row.day < end],
    }


def board(conn, store: int | None, day: date | None) -> dict:
    zone = _timezone(conn, employee=False)
    day = day or datetime.now(UTC).astimezone(zone).date()
    shifts, punches, reviews = _between(conn, day, day + timedelta(days=1), zone, None)
    rows = [row for row in calculate_variance(shifts, punches, zone, reviews=reviews)
            if row.day == day and (store is None or row.location_id == store)]
    names = _query(conn, """
        SELECT employee_id, first_name, last_name FROM employees
        WHERE tenant_id = public.app_current_tenant() AND employee_id = ANY(%s::integer[])
    """, ([row.employee_id for row in rows],))
    return {"day": day, "timezone": zone.key, "rows": rows, "employees": names}
