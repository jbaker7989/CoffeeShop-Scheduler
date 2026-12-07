"""Attendance persistence and pure elapsed-time variance calculations."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from .attendance_request import CorrectionProposal, CorrectionRequest, PunchKind, PunchRequest


class AttendanceError(Exception):
    """An HTTP-mappable attendance failure. ``code`` is a stable machine-readable reason (CS-111)."""

    def __init__(self, status: int, detail: str, *, code: str | None = None, extra: dict | None = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code
        # Known scoped state a client needs to reconcile, such as a recorded decision (CS-112).
        self.extra = extra or {}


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
class SessionSummary:
    """One work session inside a row (CS-112). Row totals stay the sum of complete sessions.

    ``origin`` separates an unlinked clock-in (``unscheduled``, the kind that files an approval
    request) from a linked punch whose business date has no assignment (``off_schedule_day``).
    """

    clock_in_id: UUID | None
    clock_in_at: datetime | None
    clock_out_at: datetime | None
    recorded_minutes: float | None
    incomplete: bool
    origin: str
    review: dict | None = None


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
    sessions: list[SessionSummary] = field(default_factory=list)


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
        _utc(p.punched_at), _utc(p.created_at or p.punched_at), edge_order[p.kind], p.id,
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
            opening = next((p for p in session.punches if p.kind == "clock_in"), None)
            worked = None if session.clock_in is None or session.clock_out is None else (
                session.clock_out - session.clock_in - session.break_time).total_seconds() / 60
            # An incomplete session has no trustworthy duration of its own (BUG-107). The row aggregate
            # keeps the existing recorded-minutes contract, which counts any clocked-out span.
            row.sessions.append(SessionSummary(
                opening.id if opening else None, session.clock_in, session.clock_out,
                None if session.incomplete else worked, session.incomplete,
                "scheduled" if shift else "unscheduled" if shift_id is None else "off_schedule_day",
            ))
            if worked is None:
                continue
            row.actual_minutes = (row.actual_minutes or 0) + worked
            if shift is not None:
                row.late_minutes += max(0, _minutes(shift.start_at, session.clock_in))
                row.early_leave_minutes += max(0, _minutes(session.clock_out, shift.end_at))
                row.overtime_minutes += max(0, worked - _minutes(shift.start_at, shift.end_at))

    for row in rows.values():
        if row.actual_minutes is not None:
            row.variance_minutes = row.actual_minutes - row.scheduled_minutes
        row.punches.sort(key=lambda p: (_utc(p.punched_at), p.id))
        row.sessions.sort(key=lambda s: (s.clock_in_at or s.clock_out_at or _CAPTURED_LAST, str(s.clock_in_id)))
    return sorted(rows.values(), key=lambda row: (
        row.day, row.location_id is None, row.location_id or 0, row.employee_id,
    ))


def _review_view(record: dict | None, include_actor: bool) -> dict:
    status = record["status"] if record else "none"
    decided_at = record["decided_at"] if record else None
    if not include_actor:
        return {"status": status, "decided_at": decided_at}
    return {"status": status, "approval_id": record["id"] if record else None, "decided_at": decided_at,
            "decided_by": record["decided_by"] if record else None}


def apply_session_reviews(rows: Iterable[Variance], reviews: dict, *, include_actor: bool) -> list[Variance]:
    """Attach each unscheduled session's own approval, looked up by its exact clock-in ID.

    ``reviews`` must already be scoped to the row's tenant and employee. A session with no record
    reports ``none``; the designated manager is never shown as the decider. Recorded minutes and
    row totals are untouched: a review label does not change recorded time.
    """
    return [replace(row, sessions=[
        replace(s, review=_review_view(reviews.get(s.clock_in_id), include_actor)) if s.origin == "unscheduled" else s
        for s in row.sessions
    ]) for row in rows]


CORRECTION_MESSAGES = {
    "invalid_punch_order": "This time would put the punches out of order, such as an end before its start. "
                           "Choose a time that keeps the session in order.",
    "break_outside_session": "This time would place a break outside its work session. "
                             "Choose a time between the clock-in and the clock-out.",
    "zero_duration_session": "This time would leave a session with no worked time. Choose a different time.",
    "ambiguous_timestamp_tie": "This time exactly matches another punch in the same session, so the order "
                               "would be ambiguous. Choose a different time.",
}
_STALE = "Attendance changed after this correction was reviewed. Review the correction again."
# A replacement is captured after every existing punch, so it sorts last among equal instants.
_CAPTURED_LAST = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class CorrectionImpact:
    target: Punch
    rows: list[dict]
    validation: str | None
    date_moved: bool
    evidence: list[tuple]


def _projection(row: Variance | None) -> dict | None:
    if row is None:
        return None
    return {
        "scheduled_minutes": row.scheduled_minutes, "actual_minutes": row.actual_minutes,
        "variance_minutes": row.variance_minutes, "incomplete": row.incomplete, "unscheduled": row.unscheduled,
    }


def _worked(session: _Session) -> float | None:
    if session.clock_in is None or session.clock_out is None:
        return None
    return (session.clock_out - session.clock_in - session.break_time).total_seconds() / 60


def _inconsistencies(sessions: list[_Session]) -> set[tuple[str, UUID]]:
    """Name each pairing inconsistency by the punch that carries it.

    A punch outside any work session is ``orphan``; an incomplete work session is identified by
    its clock-in. Identities, not counts, are compared, so a correction cannot trade an existing
    inconsistency for a new one (BUG-104).
    """
    found = set()
    for session in sessions:
        if session.clock_in is None:
            found.update(("orphan", p.id) for p in session.punches)
        elif session.incomplete:
            found.add(("incomplete", session.punches[0].id))
    return found


def _stream_validation(before: list[Punch], after: list[Punch], candidate: Punch) -> str | None:
    """Reject a proposal that adds a pairing inconsistency to its linked stream.

    A correction may repair or keep an existing inconsistency, so an existing incomplete stream
    stays repairable, but it may not introduce one. Equal instants are rejected only when the
    candidate introduces them, so ties already in the stream keep their capture-order behavior.
    """
    old, new = list(_sessions(before)), list(_sessions(after))

    def empty(sessions):
        return sum(1 for session in sessions if (minutes := _worked(session)) is not None and minutes <= 0)

    if empty(new) > empty(old):
        return "zero_duration_session"
    if _inconsistencies(new) - _inconsistencies(old):
        owner = next(s for s in new if any(p is candidate for p in s.punches))
        if candidate.kind in ("break_start", "break_end") and owner.clock_in is None:
            return "break_outside_session"
        return "invalid_punch_order"
    instant = _utc(candidate.punched_at)
    if any(p is not candidate and _utc(p.punched_at) == instant for p in after):
        return "ambiguous_timestamp_tie"
    return None


def _evidence(punches: Iterable[Punch], shifts: Iterable[ScheduledShift]) -> list[tuple]:
    def instant(value):
        return None if value is None else _utc(value).isoformat()

    return sorted(
        [("punch", str(p.id), str(p.shift_id), p.kind, instant(p.punched_at), instant(p.created_at), p.location_id)
         for p in punches]
        + [("shift", str(s.shift_id), str(s.employee_id), s.location_id, instant(s.start_at), instant(s.end_at))
           for s in shifts],
        key=repr,
    )


def correction_impact(
    shifts: Iterable[ScheduledShift], punches: Iterable[Punch], timezone: str | ZoneInfo,
    target_id: UUID, proposed_at: datetime,
) -> CorrectionImpact:
    """Project a correction with the board calculation, before and after substituting the punch time.

    Only rows owned by the corrected employee that contain the target's linked stream, before or
    after the change, or that hold its scheduled shift are affected. Other streams on those rows are
    part of the projection so the preview matches the board for employees with several shifts.
    """
    if proposed_at.utcoffset() is None:
        raise ValueError("A proposed punch time must have a timezone")
    zone = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
    shifts, punches = list(shifts), list(punches)
    target = next((p for p in punches if p.id == target_id), None)
    if target is None:
        raise ValueError("The corrected punch is not among the loaded punches")
    candidate = replace(target, punched_at=proposed_at, created_at=_CAPTURED_LAST)
    revised = [candidate if p is target else p for p in punches]
    stream_key = (target.employee_id, target.shift_id)

    def in_stream(punch):
        return (punch.employee_id, punch.shift_id) == stream_key

    before = {(r.employee_id, r.day, r.location_id): r for r in calculate_variance(shifts, punches, zone)}
    after = {(r.employee_id, r.day, r.location_id): r for r in calculate_variance(shifts, revised, zone)}
    keys = {key for rows in (before, after) for key, row in rows.items()
            if key[0] == target.employee_id and any(in_stream(p) for p in row.punches)}
    for shift in shifts:
        if (shift.employee_id, shift.shift_id) == stream_key:
            keys.add((shift.employee_id, _utc(shift.start_at).astimezone(zone).date(), shift.location_id))

    def day_of(rows, punch):
        return next(key[1] for key, row in rows.items() if any(p is punch for p in row.punches))

    ordered = sorted(keys, key=lambda key: (key[1], key[2] is None, key[2] or 0))
    affected_shifts = [s for s in shifts if (s.employee_id, _utc(s.start_at).astimezone(zone).date(),
                                             s.location_id) in keys]
    affected_punches = {p.id: p for key in keys if key in before for p in before[key].punches}
    affected_punches.update((p.id, p) for p in punches if in_stream(p))
    return CorrectionImpact(
        target=target,
        rows=[{"business_date": key[1], "location_id": key[2],
               "before": _projection(before.get(key)), "after": _projection(after.get(key))} for key in ordered],
        validation=_stream_validation([p for p in punches if in_stream(p)],
                                      [p for p in revised if in_stream(p)], candidate),
        date_moved=day_of(before, target) != day_of(after, candidate),
        evidence=_evidence(affected_punches.values(), affected_shifts),
    )


# The database adapter is loaded at call time so the calculator can run without
# psycopg or a connection. execute_statement provides the shared CS-041 span.
def _query(conn, statement, params=()):
    from psycopg.rows import dict_row

    from data_access.session import execute_statement

    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(cursor, statement, params).fetchall()


_PUNCH_COLUMNS = "id, employee_id, shift_id, kind, punched_at, source, corrected_from, correction_note, created_at"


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


def attendance_lock_key(tenant_id, employee_id: int) -> str:
    """The advisory-lock identity shared by every writer of one employee's punches (CS-111).

    Employee punches, the auto-logout sweep and corrections take it before reading or writing,
    so an approval cannot commit against punches that changed after it read them.
    """
    return f"attendance:{UUID(str(tenant_id))}:{int(employee_id)}"


def lock_attendance(conn, employee_id: int) -> None:
    _query(conn, """
        SELECT pg_advisory_xact_lock(hashtextextended(
            'attendance:' || public.app_current_tenant()::text || ':' || %s::integer::text, 0)) AS locked
    """, (employee_id,))


def punch(conn, employee_id: int, body: PunchRequest) -> dict:
    """Record a server-timestamped raw punch or return its existing row."""
    from psycopg.errors import InsufficientPrivilege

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
    try:
        with conn.transaction():
            lock_attendance(conn, employee_id)
            rows = _query(conn, f"""
                INSERT INTO time_entries (tenant_id, employee_id, id, shift_id, kind, punched_at)
                VALUES (public.app_current_tenant(), %s, COALESCE(%s, gen_random_uuid()), %s, %s, clock_timestamp())
                ON CONFLICT DO NOTHING RETURNING {_PUNCH_COLUMNS}
            """, (employee_id, body.request_id, body.shift_id, body.kind))
            # Unscheduled clock-in: route the new punch to the chosen manager for approval.
            if rows and body.kind == "clock_in" and body.shift_id is None and body.manager_id is not None:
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


def _replay(row: dict, body: PunchRequest) -> dict:
    if row["shift_id"] != body.shift_id or row["kind"] != body.kind or row["corrected_from"] is not None:
        raise AttendanceError(409, "This punch request ID was already used.")
    return row | {"unscheduled": row["shift_id"] is None}


def _correction_target(conn, shift_id: UUID, body: CorrectionProposal) -> dict:
    """Resolve the punch by tenant, employee, shift and ID. Foreign and unknown IDs look the same."""
    rows = _query(conn, f"""
        SELECT {_PUNCH_COLUMNS}, (
            SELECT successor.id FROM time_entries successor
            WHERE successor.tenant_id = p.tenant_id AND successor.employee_id = p.employee_id
              AND successor.corrected_from = p.id
        ) AS successor_id
        FROM time_entries p
        WHERE p.tenant_id = public.app_current_tenant() AND p.shift_id = %s AND p.employee_id = %s AND p.id = %s
    """, (shift_id, body.employee_id, body.punch_id))
    if not rows:
        raise AttendanceError(404, "Punch was not found for this shift.")
    return rows[0]


def _stream_days(conn, shift_id: UUID, body: CorrectionProposal, zone: ZoneInfo) -> set[date]:
    """Business days the linked stream occupies before or after the change, plus its scheduled day."""
    stream = [Punch(**row) for row in _query(conn, f"""
        SELECT {_PUNCH_COLUMNS} FROM time_entries p
        WHERE p.tenant_id = public.app_current_tenant() AND p.employee_id = %s AND p.shift_id = %s
          AND NOT EXISTS (
              SELECT 1 FROM time_entries replacement
              WHERE replacement.tenant_id = p.tenant_id AND replacement.employee_id = p.employee_id
                AND replacement.corrected_from = p.id
          )
    """, (body.employee_id, shift_id))]
    revised = [replace(p, punched_at=body.punched_at, created_at=_CAPTURED_LAST) if p.id == body.punch_id else p
               for p in stream]
    days = {_utc(session.clock_in or session.punches[0].punched_at).astimezone(zone).date()
            for punches in (stream, revised) for session in _sessions(punches)}
    days.update(_utc(row["start_at"]).astimezone(zone).date() for row in _query(conn, f"""
        SELECT start_at FROM ({PUBLISHED_ASSIGNMENTS}) published WHERE shift_id = %s AND employee_id = %s
    """, (shift_id, body.employee_id)))
    return days


def _lock_schedule_weeks(conn, days: set[date]) -> None:
    """Share the publication store/week locks for the weeks that can schedule the affected days.

    Publication and other published-schedule writers hold these exclusively, so the scheduled
    inputs read after this point cannot change before the approval commits. Locks are taken in
    sorted order after the attendance lock; publication never takes the attendance lock.
    """
    first, last = min(days), max(days)
    weeks = {day - timedelta(days=day.weekday()) for day in days}
    weeks.update(row["week_start"] for row in _query(conn, """
        SELECT DISTINCT week_start FROM schedules
        WHERE tenant_id = public.app_current_tenant() AND week_start BETWEEN %s AND %s
    """, (first - timedelta(days=6), last)))
    for week in sorted(weeks):
        _query(conn, """
            SELECT pg_advisory_xact_lock_shared(hashtextextended(
                'schedule-week:' || public.app_current_tenant()::text || ':' || %s::date::text, 0)) AS locked
        """, (week,))


def _review(conn, shift_id: UUID, body: CorrectionProposal, *, lock_weeks: bool) -> tuple[dict, str | None]:
    zone = _timezone(conn, employee=False)
    days = _stream_days(conn, shift_id, body, zone)
    if lock_weeks:
        _lock_schedule_weeks(conn, days)
    shifts, punches = _between(conn, min(days), max(days) + timedelta(days=1), zone, None,
                               only_employee=body.employee_id)
    impact = correction_impact(shifts, punches, zone, body.punch_id, body.punched_at)
    tenant = _query(conn, "SELECT public.app_current_tenant() AS id")[0]["id"]
    preview = {
        "punch_id": body.punch_id, "employee_id": body.employee_id, "shift_id": shift_id,
        "kind": impact.target.kind, "timezone": zone.key,
        "original_punched_at": impact.target.punched_at.astimezone(zone),
        "proposed_punched_at": body.punched_at.astimezone(zone),
        "date_moved": impact.date_moved, "rows": impact.rows,
        "validation": impact.validation and {"code": impact.validation,
                                             "message": CORRECTION_MESSAGES[impact.validation]},
    }
    if impact.validation:
        return preview, None
    # The revision binds the reviewed proposal to every input of the projection. It is evidence of
    # what the manager saw, recomputed under lock at approval, never a credential.
    revision = hashlib.sha256(json.dumps({
        "operation": "time_entry.correct", "tenant": str(tenant), "shift": str(shift_id),
        "employee": body.employee_id, "punch": str(body.punch_id),
        "proposed": _utc(body.punched_at).isoformat(), "note": body.note, "timezone": zone.key,
        "evidence": impact.evidence, "rows": impact.rows,
    }, default=str, sort_keys=True).encode()).hexdigest()
    return preview, revision


def preview_correction(conn, shift_id: UUID, body: CorrectionProposal) -> dict:
    """Project a punch correction without writing it. Run it in a read-only consistent snapshot."""
    if _correction_target(conn, shift_id, body)["successor_id"] is not None:
        raise AttendanceError(409, "This punch has already been corrected. Reload attendance and review the "
                                   "current punch.", code="attendance_changed")
    preview, revision = _review(conn, shift_id, body, lock_weeks=False)
    return preview | {"revision": revision}


def correct(conn, shift_id: UUID, actor: str, body: CorrectionRequest) -> dict:
    """Append a reviewed correction and its audit row, revalidating the reviewed impact under lock.

    Every caller of this service gets the same guard, not just the HTTP route. A retry of the same
    proposal after commit returns the recorded replacement instead of a second correction.
    """
    from psycopg.errors import InsufficientPrivilege

    if body.revision is None:
        raise AttendanceError(428, "Review the impact of this correction before approving it.",
                              code="preview_required")
    try:
        with conn.transaction():
            lock_attendance(conn, body.employee_id)
            target = _correction_target(conn, shift_id, body)
            if target["successor_id"] is not None:
                return _replayed_correction(conn, target, body)
            preview, revision = _review(conn, shift_id, body, lock_weeks=True)
            if preview["validation"]:
                raise AttendanceError(422, preview["validation"]["message"], code=preview["validation"]["code"])
            if revision != body.revision:
                raise AttendanceError(409, _STALE, code="attendance_changed")
            rows = _query(conn, f"""
                SELECT {_PUNCH_COLUMNS} FROM public.record_time_entry_correction(%s, %s, %s, %s, %s, %s)
            """, (shift_id, body.employee_id, body.punch_id, body.punched_at, body.note, actor))
    except InsufficientPrivilege:
        raise AttendanceError(403, "Correction is unavailable for this account.") from None
    if not rows:
        # The attendance lock makes this unreachable for app writers; keep the definer's outcome explicit.
        raise AttendanceError(409, _STALE, code="attendance_changed")
    return rows[0] | {"replayed": False}


def _replayed_correction(conn, target: dict, body: CorrectionRequest) -> dict:
    successor, = _query(conn, f"""
        SELECT {_PUNCH_COLUMNS} FROM time_entries
        WHERE tenant_id = public.app_current_tenant() AND employee_id = %s AND id = %s
    """, (body.employee_id, target["successor_id"]))
    if successor["punched_at"] == body.punched_at and successor["correction_note"] == body.note:
        return successor | {"replayed": True}
    raise AttendanceError(409, "This punch has already been corrected. Reload attendance and review the "
                               "current punch.", code="attendance_changed")


def _with_reviews(conn, rows: list[Variance], *, include_actor: bool) -> list[Variance]:
    keys = [(row.employee_id, s.clock_in_id) for row in rows for s in row.sessions
            if s.origin == "unscheduled" and s.clock_in_id is not None]
    found = _query(conn, """
        SELECT a.id, a.time_entry_id, a.status, a.decided_at, a.decided_by
        FROM unscheduled_punch_approvals a
        JOIN unnest(%s::integer[], %s::uuid[]) AS k(employee_id, time_entry_id)
          ON (a.employee_id, a.time_entry_id) = (k.employee_id, k.time_entry_id)
        WHERE a.tenant_id = public.app_current_tenant()
    """, ([k[0] for k in keys], [k[1] for k in keys])) if keys else []
    return apply_session_reviews(rows, {r["time_entry_id"]: r for r in found}, include_actor=include_actor)


_DECISION_LABELS = {"approved": "approved", "rejected": "disputed"}


def decide_unscheduled(conn, approval_id: UUID, actor: str, decision: str) -> dict:
    """Record a manager decision once, with its actor and an audit row, through the 0063 definer."""
    from psycopg.errors import InsufficientPrivilege

    status = {"approve": "approved", "reject": "rejected"}[decision]
    try:
        with conn.transaction():
            rows = _query(conn, """
                SELECT id, status, decided_at, decided_by, outcome
                FROM public.decide_unscheduled_punch_approval(%s, %s, %s)
            """, (approval_id, status, actor))
    except InsufficientPrivilege:
        raise AttendanceError(403, "Approval is unavailable for this account.") from None
    if not rows:
        raise AttendanceError(404, "Approval request not found.")
    row = rows[0]
    outcome = row.pop("outcome")
    if outcome == "conflict":
        raise AttendanceError(
            409, f"This request was already {_DECISION_LABELS[row['status']]}. Refresh to see the recorded decision.",
            code="decision_conflict", extra={"decision": {key: row[key] for key in ("status", "decided_at",
                                                                                    "decided_by")}},
        )
    return row | {"replayed": outcome == "replayed"}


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
    WHERE start_at >= %(start)s AND start_at < %(end)s
      AND (%(employee)s::integer IS NULL OR employee_id = %(employee)s::integer)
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
          AND (%(employee)s::integer IS NULL OR p.employee_id = %(employee)s::integer)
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


def _between(conn, start: date, end: date, zone: ZoneInfo, employee_id: int | None,
             *, only_employee: int | None = None):
    """Load published shifts and effective punches for a local-date window.

    ``employee_id`` selects the employee self-service path; ``only_employee`` bounds a manager
    read to one employee (the correction preview) without changing the board's semantics.
    """
    lower = datetime.combine(start, time.min, zone).astimezone(UTC)
    upper = datetime.combine(end, time.min, zone).astimezone(UTC)
    scope = employee_id if employee_id is not None else only_employee
    if employee_id is None:
        shifts = _query(conn, _MANAGER_SHIFTS, {"start": lower, "end": upper, "employee": only_employee})
        location_join = "LEFT JOIN shifts s ON (s.tenant_id, s.shift_id) = (p.tenant_id, p.shift_id)"
    else:
        shifts = _query(conn, _EMPLOYEE_SHIFTS, (employee_id, employee_id, lower, upper))
        location_join = "LEFT JOIN public.employee_attendance_shift_locations() s ON s.shift_id = p.shift_id"
    columns = ", ".join("p." + name for name in _PUNCH_COLUMNS.split(", "))
    punches = _query(conn, _PUNCH_WINDOW + f"""
        SELECT {columns}, s.location_id FROM selected p {location_join}
    """, {"start": lower, "end": upper, "employee": scope})
    return [ScheduledShift(**row) for row in shifts], [Punch(**row) for row in punches]


def timesheet(conn, employee_id: int, week: date | None, *, clock: bool = False) -> dict:
    zone = _timezone(conn, employee=True)
    now = datetime.now(UTC)
    today = now.astimezone(zone).date()
    week = week or today - timedelta(days=today.weekday())
    start, end = (today - timedelta(days=1), today + timedelta(days=1)) if clock else (week, week + timedelta(days=7))
    shifts, punches = _between(conn, start, end, zone, employee_id)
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
    rows = [row for row in calculate_variance(shifts, punches, zone) if start <= row.day < end]
    return {"timezone": zone.key, "today": today, "week": week,
            "rows": _with_reviews(conn, rows, include_actor=False)}


def board(conn, store: int | None, day: date | None) -> dict:
    zone = _timezone(conn, employee=False)
    day = day or datetime.now(UTC).astimezone(zone).date()
    shifts, punches = _between(conn, day, day + timedelta(days=1), zone, None)
    rows = [row for row in calculate_variance(shifts, punches, zone)
            if row.day == day and (store is None or row.location_id == store)]
    names = _query(conn, """
        SELECT employee_id, first_name, last_name FROM employees
        WHERE tenant_id = public.app_current_tenant() AND employee_id = ANY(%s::integer[])
    """, ([row.employee_id for row in rows],))
    # The immediate predecessor of each corrected punch, so the board shows before and after (CS-111).
    predecessors = list({str(p.corrected_from) for row in rows for p in row.punches if p.corrected_from})
    previous = _query(conn, """
        SELECT id, punched_at FROM time_entries
        WHERE tenant_id = public.app_current_tenant() AND id = ANY(%s::uuid[])
    """, (predecessors,)) if predecessors else []
    return {"day": day, "timezone": zone.key, "rows": _with_reviews(conn, rows, include_actor=True),
            "employees": names, "previous_punch_times": {str(p["id"]): p["punched_at"] for p in previous}}
