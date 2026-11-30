"""Transactional draft-only edits with live compliance and coverage checks."""

from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.rows import dict_row

from data_access.session import execute_statement
from data_access.soft_delete import list_including_deleted, soft_delete

from .schedule_coverage import check_coverage
from .schedule_edit_request import AssignmentAdd
from .schedule_publish import PublicationError, _assignments, _check, _target, lock_store_week


def _reject(status, code, message, issues=None):
    error = PublicationError(status, message, issues)
    error.detail["code"] = code
    raise error


def _draft_target(conn, tenant_id, schedule_id, *, lock=False):
    try:
        target = _target(conn, schedule_id, lock=lock, draft_revision=True)
    except PublicationError as exc:
        if exc.status == 404 and list_including_deleted(
            conn, "schedules", tenant_id=tenant_id, where=("schedule_id = %s AND status = 'superseded'", (schedule_id,)),
        ):
            _reject(409, "not_draft", "Only a draft schedule can be edited.")
        raise
    if target["status"] != "draft":
        _reject(409, "not_draft", "Only a draft schedule can be edited.")
    return target


def _new_assignment(conn, target, payload, old):
    if isinstance(payload, AssignmentAdd):
        with conn.cursor(row_factory=dict_row) as cursor:
            employee = execute_statement(cursor, """
                SELECT employee_id, food_protection_cert, is_key_holder, skill_level
                FROM employees WHERE tenant_id = app_current_tenant() AND employee_id = %s AND deleted_at IS NULL
            """, (payload.employee_id,)).fetchone()
        if employee is None:
            _reject(404, "employee", "Employee not found.")
        if payload.station_id is not None and execute_statement(conn, """
            SELECT 1 FROM stations WHERE tenant_id = app_current_tenant()
              AND location_id = %s AND station_id = %s AND deleted_at IS NULL
        """, (target["location_id"], payload.station_id)).fetchone() is None:
            _reject(422, "station", "The station is unavailable at this store.")
        values = {**employee, "role": payload.role, "station_id": payload.station_id}
    else:
        values = old

    return {
        **values,
        "shift_id": uuid4(),
        "location_id": target["location_id"],
        "start_at": payload.start_at,
        "end_at": payload.end_at,
        # A coverage flag for the previous interval cannot verify a changed interval.
        "is_meal_break_covered": None,
    }


def _write(conn, tenant_id, actor, schedule_id, rows, old, new):
    if old is not None:
        shift = old["shift_id"]
        deleted = soft_delete(
            conn, "shift_assignments", tenant_id=tenant_id, actor_id=actor,
            where=("shift_id = %s AND employee_id = %s", (shift, old["employee_id"])),
        )
        if deleted != 1:
            _reject(409, "stale_version", "The assignment changed. Reload the draft.")
        if sum(row["shift_id"] == shift for row in rows) == 1:
            deleted = soft_delete(conn, "shifts", tenant_id=tenant_id, actor_id=actor, where=("shift_id = %s", (shift,)))
            if deleted != 1:
                _reject(409, "stale_version", "The shift changed. Reload the draft.")
    if new is not None:
        execute_statement(conn, """
            INSERT INTO shifts (tenant_id, shift_id, schedule_id, location_id, station_id, start_at, end_at, role)
            VALUES (app_current_tenant(), %s, %s, %s, %s, %s, %s, %s)
        """, (new["shift_id"], schedule_id, new["location_id"], new["station_id"], new["start_at"], new["end_at"], new["role"]))
        execute_statement(conn, """
            INSERT INTO shift_assignments (tenant_id, shift_id, employee_id)
            VALUES (app_current_tenant(), %s, %s)
        """, (new["shift_id"], new["employee_id"]))


def edit_assignment(conn, tenant_id, actor, schedule_id, revision, *, operation, assignment=None, payload=None):
    target = _draft_target(conn, tenant_id, schedule_id)
    lock_store_week(conn, tenant_id, target)
    locked = _draft_target(conn, tenant_id, schedule_id, lock=True)
    if (locked["location_id"], locked["week_start"]) != (target["location_id"], target["week_start"]):
        _reject(409, "stale_version", "The draft store or week changed. Reload the schedule.")
    target = locked
    if target["row_version"] != revision:
        _reject(409, "stale_version", "This draft changed since you opened it. The latest schedule is being loaded.")

    rows = _assignments(conn, schedule_id)
    for row in rows:
        for field in ("start_at", "end_at"):
            if row[field] is not None:
                row[field] = row[field].astimezone(UTC)
    old = next((row for row in rows if (row["shift_id"], row["employee_id"]) == assignment), None)
    if operation != "add" and old is None:
        _reject(404, "assignment", "Assignment not found in this draft.")
    new = _new_assignment(conn, target, payload, old) if payload is not None else None
    clock = execute_statement(conn, """
        SELECT timezone, clock_timestamp() FROM tenants WHERE id = app_current_tenant()
    """).fetchone()
    try:
        timezone, now = clock or (None, None)
        zone = ZoneInfo(timezone)
        week = target["week_start"]
        week_end = datetime.combine(week + timedelta(days=7), time(), zone).astimezone(UTC)
    except (OverflowError, TypeError, ValueError, ZoneInfoNotFoundError):
        _reject(422, "schedule_week", "The draft week or tenant timezone is invalid.")
    affected = [row for row in (old, new) if row is not None]
    for row in affected:
        start, end = row["start_at"], row["end_at"]
        if start is None or end is None or not week <= start.astimezone(zone).date() or not start < end <= week_end:
            _reject(422, "schedule_week", "The assignment must fit within the draft week.")

    proposed = [row for row in rows if row is not old]
    if new is not None:
        proposed.append(new)
    changed = (new["shift_id"], new["employee_id"]) if new is not None else None
    issues = _check(conn, tenant_id, target, proposed, now, changed_assignment=changed)
    if operation == "remove":
        # Judge the cancelled shift as the proposed change, then rely on the
        # post-removal checks above for the remaining employees and crew.
        issues.extend(_check(conn, tenant_id, target, rows, now, changed_assignment=assignment, only_changed=True))
    if issues:
        _reject(422, "legality", "Draft edit refused by schedule rules.", issues)
    hard, warnings = check_coverage(conn, target, zone, proposed, affected)
    if hard:
        _reject(422, "coverage", "Draft edit refused by coverage rules.", hard)

    _write(conn, tenant_id, actor, schedule_id, rows, old, new)
    next_revision = execute_statement(conn, """
        UPDATE schedules SET row_version = row_version + 1
        WHERE tenant_id = app_current_tenant() AND schedule_id = %s AND status = 'draft' AND row_version = %s
          AND deleted_at IS NULL
        RETURNING row_version
    """, (schedule_id, revision)).fetchone()
    if next_revision is None:
        _reject(409, "stale_version", "This draft changed. The latest schedule is being loaded.")
    employee = (new or old)["employee_id"]
    execute_statement(conn, "SELECT public.record_schedule_edit(%s, %s, %s, %s, %s, %s)", (
        schedule_id, actor, operation, employee, old["shift_id"] if old else None, new["shift_id"] if new else None,
    ))
    return {
        "row_version": next_revision[0],
        "assignment_id": f'{new["shift_id"]}:{employee}' if new else None,
        "warnings": warnings,
    }
