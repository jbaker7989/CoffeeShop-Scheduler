"""Time-off request lifecycle (CS-074): employee requests, manager decisions, solver-honoured.

Pure functions over an open connection (the caller sets the session role): the employee path runs
as ``app_employee`` (self-scoped by RLS), the manager path as ``app_rw``. Approving a request that
collides with an already-published shift returns the conflicting shifts so the manager re-publishes
— the published shift is never silently dropped.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg

from data_access.session import execute_statement

_ACTIVE = ("requested", "approved")


class TimeOffError(Exception):
    """A refused time-off operation, carrying an HTTP status and a stable code."""

    def __init__(self, status: int, code: str, message: str, conflicts: list[dict] | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.conflicts = conflicts or []
        super().__init__(message)


def _row(cursor) -> dict | None:
    record = cursor.fetchone()
    if record is None:
        return None
    columns = [column.name for column in cursor.description]
    return dict(zip(columns, record, strict=True))


def _rows(cursor) -> list[dict]:
    columns = [column.name for column in cursor.description]
    return [dict(zip(columns, record, strict=True)) for record in cursor.fetchall()]


def create_request(conn, employee_id: int, start_date: date, end_date: date, reason: str | None) -> dict:
    """File a new ``requested`` leave for the signed-in employee; overlap with a live one is refused."""
    if start_date > end_date:
        raise TimeOffError(422, "invalid_range", "The start date must be on or before the end date.")
    try:
        # A savepoint so a rejected overlap does not abort the caller's surrounding transaction.
        with conn.transaction():
            cursor = execute_statement(
                conn,
                """
                INSERT INTO time_off_requests (tenant_id, employee_id, start_date, end_date, reason)
                VALUES (app_current_tenant(), %s, %s, %s, %s)
                RETURNING id, employee_id, start_date, end_date, reason, status, requested_at
                """,
                (employee_id, start_date, end_date, reason),
            )
            row = _row(cursor)
    except psycopg.errors.ExclusionViolation:
        raise TimeOffError(
            409, "overlap", "This leave overlaps a request you already have pending or approved."
        ) from None
    return row


def list_own(conn, employee_id: int) -> list[dict]:
    cursor = execute_statement(
        conn,
        """
        SELECT id, start_date, end_date, reason, status, requested_at, decided_at, decision_note
        FROM time_off_requests WHERE employee_id = %s ORDER BY start_date DESC, requested_at DESC
        """,
        (employee_id,),
    )
    return _rows(cursor)


def cancel_own(conn, employee_id: int, request_id: UUID) -> dict:
    """An employee may withdraw only their own still-``requested`` leave."""
    # Treat a caller/session identity mismatch as a miss before the function can update a row.
    cursor = execute_statement(
        conn,
        """
        SELECT id, start_date, end_date, status
        FROM public.employee_cancel_time_off(
            CASE WHEN public.app_current_employee() = %s THEN %s::uuid END
        )
        """,
        (employee_id, request_id),
    )
    row = _row(cursor)
    if row is None:
        raise TimeOffError(409, "not_cancellable", "Only a still-pending request you own can be cancelled.")
    return row


def list_for_manager(conn, status: str | None = None) -> list[dict]:
    if status is not None and status not in ("requested", "approved", "denied", "cancelled"):
        raise TimeOffError(422, "invalid_status", "Unknown time-off status filter.")
    clause = "WHERE status = %s" if status else ""
    params = (status,) if status else ()
    cursor = execute_statement(
        conn,
        f"""
        SELECT id, employee_id, start_date, end_date, reason, status, requested_at, decided_at,
               decided_by, decision_note
        FROM time_off_requests {clause} ORDER BY requested_at DESC
        """,
        params,
    )
    return _rows(cursor)


def _published_conflicts(conn, employee_id: int, start_date: date, end_date: date) -> list[dict]:
    """Published shifts assigned to the employee whose local date falls inside the leave span."""
    cursor = execute_statement(
        conn,
        """
        WITH tz AS (SELECT timezone FROM tenants WHERE id = app_current_tenant())
        SELECT sh.shift_id, sh.location_id, sh.start_at, sh.end_at
        FROM shift_assignments a
        JOIN shifts sh ON (sh.tenant_id, sh.shift_id) = (a.tenant_id, a.shift_id)
        JOIN schedules s ON (s.tenant_id, s.schedule_id) = (sh.tenant_id, sh.schedule_id)
        CROSS JOIN tz
        WHERE a.employee_id = %s AND s.status = 'published'
          AND a.deleted_at IS NULL AND sh.deleted_at IS NULL AND s.deleted_at IS NULL
          AND (sh.start_at AT TIME ZONE tz.timezone)::date <= %s
          AND (sh.start_at AT TIME ZONE tz.timezone)::date >= %s
        ORDER BY sh.start_at
        """,
        (employee_id, end_date, start_date),
    )
    return _rows(cursor)


def decide(conn, request_id: UUID, actor: str, *, approve: bool, note: str | None) -> dict:
    """Manager approval/denial. Approval records the decision and reports published-shift conflicts
    (which the manager resolves by re-drafting and re-publishing); it never drops the shift."""
    target = decision = "approved" if approve else "denied"
    cursor = execute_statement(
        conn,
        "SELECT employee_id, start_date, end_date, status FROM time_off_requests WHERE id = %s",
        (request_id,),
    )
    current = _row(cursor)
    if current is None:
        raise TimeOffError(404, "not_found", "Time-off request not found.")
    if current["status"] != "requested":
        raise TimeOffError(409, "not_pending", f"A {current['status']} request cannot be {target}.")

    conflicts: list[dict] = []
    if approve:
        execute_statement(conn, "SELECT public.lock_schedule_evidence(public.app_current_tenant())")
        conflicts = _published_conflicts(conn, current["employee_id"], current["start_date"], current["end_date"])

    cursor = execute_statement(
        conn,
        """
        UPDATE time_off_requests
        SET status = %s, decided_at = now(), decided_by = %s, decision_note = %s
        WHERE id = %s AND status = 'requested'
        RETURNING id, employee_id, start_date, end_date, status, decided_at, decision_note
        """,
        (decision, actor, note, request_id),
    )
    row = _row(cursor)
    if row is None:  # lost a race to a concurrent decision
        raise TimeOffError(409, "not_pending", "The request was decided by someone else; reload.")
    execute_statement(conn, "SELECT record_time_off_decision(%s, %s, %s)", (request_id, actor, f"time_off.{decision}"))
    row["conflicts"] = conflicts
    return row
