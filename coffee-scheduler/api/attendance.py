"""Attendance persistence and pure elapsed-time variance calculations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from .attendance_request import CorrectionRequest, PunchKind, PunchRequest


class AttendanceError(Exception):
    def __init__(self, status: int, detail: str):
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


def correct(conn, shift_id: UUID, actor: str, body: CorrectionRequest) -> dict:
    from psycopg.errors import InsufficientPrivilege

    try:
        with conn.transaction():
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
    columns = ", ".join("p." + name for name in _PUNCH_COLUMNS.split(", "))
    # This scoped join adds metadata in the same bounded window query. Joining
    # only opening edges prevents stray outs and a second clock-in inheriting it.
    decision_fields = ", a.id AS approval_id, a.decided_at, a.decided_by" if employee_id is None else ""
    punches = _query(conn, _PUNCH_WINDOW + f"""
        SELECT {columns}, s.location_id, a.status AS review_status {decision_fields}
        FROM selected p {location_join}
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
