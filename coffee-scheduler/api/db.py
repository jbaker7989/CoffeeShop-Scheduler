"""Database access for the gateway.

Tenant lookup intentionally runs as the DSN's owner role.  Tenant-scoped reads
switch to the appropriate app role inside a transaction through the shared RLS session helper.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from threading import Lock
from uuid import UUID

from psycopg.errors import DeadlockDetected, ExclusionViolation, SerializationFailure
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from data_access.session import execute_statement, open_session_context

from . import open_shift_claims
from .availability import AvailabilityQuery, AvailabilityReplacement
from .callouts import CalloutReport, report_callout
from .config import GATEWAY_DATABASE_URL
from .cover_search import DEFAULT_CANDIDATE_CAP, DEFAULT_SHORTLIST, check_access, validate_request
from .cover_search import find_cover as _find_cover
from .open_shifts import (
    OpenShiftCreate,
    OpenShiftPost,
    OpenShiftSolverPost,
    create_open_shift,
    list_open_shifts,
    post_open_shift,
    post_solver_vacancy,
)
from .schedule_edit import edit_assignment
from .schedule_publish import PublicationError, preflight, publish, versions

_STORE_COLUMNS = (
    "location_id",
    "store_location",
    "max_staff_on_floor",
    "stations",
    "profile_type",
    "basis",
)

_AVAILABILITY_COLUMNS = """
    day_of_week, start_minute, end_minute, is_available, effective_from, effective_to
"""


class AvailabilityConflict(Exception):
    """An overlapping availability write conflicted with the replacement."""


class GatewayDatabase:
    """Own the store and routing connections for one application."""

    def __init__(self) -> None:
        self._pool: ConnectionPool | None = None
        self._lock = Lock()

    def _pool_for_request(self) -> ConnectionPool:
        with self._lock:
            if self._pool is None:
                # PgBouncer can assign a different backend for each transaction.
                pool = ConnectionPool(
                    conninfo=GATEWAY_DATABASE_URL, kwargs={"prepare_threshold": None}, min_size=1, open=False
                )
                pool.open()
                self._pool = pool
            return self._pool

    def close(self) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.close()
                self._pool = None

    def resolve_active_slug(self, slug: str) -> str | None:
        """Resolve active and trial tenants for public routing."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            row = conn.execute(
                "SELECT id FROM tenants WHERE slug=%s AND status IN ('active', 'trial')",
                (slug,),
            ).fetchone()
        return str(row[0]) if row else None

    def fetch_employee_profile(self, tenant_id: str, employee_id: int) -> dict | None:
        """Read the shell identity through employee RLS on the roster."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            with conn.cursor(row_factory=dict_row) as cur:
                execute_statement(
                    cur,
                    "SELECT first_name, last_name, home_location_id, "
                    "public.employee_schedule_timezone() AS timezone FROM employees "
                    "WHERE tenant_id = %s AND employee_id = %s",
                    (tenant_id, employee_id),
                )
                return cur.fetchone()

    def fetch_employee_schedule(self, tenant_id: str, employee_id: int, week_start: date) -> dict | None:
        """Read the employee's published assignments in the requested week."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            timezone = execute_statement(conn, "SELECT public.employee_schedule_timezone()").fetchone()[0]
            if timezone is None:
                return None
            with conn.cursor(row_factory=dict_row) as cursor:
                shifts = execute_statement(
                    cursor,
                    """
                    SELECT shift_id, location_id, (start_at AT TIME ZONE %s)::date AS date,
                           start_at, end_at, role, station_id, is_meal_break_covered
                    FROM public.employee_published_schedule(%s)
                    WHERE week_start = %s AND start_at IS NOT NULL AND end_at IS NOT NULL
                    ORDER BY start_at, shift_id
                    """,
                    (timezone, employee_id, week_start),
                ).fetchall()
        return {"timezone": timezone, "shifts": shifts}

    @contextmanager
    def _publication_session(
        self, role: str, tenant_id: str, *, employee_id: int | None = None, repeatable_read: bool = False,
    ):
        with self._pool_for_request().connection() as conn, conn.transaction():
            if repeatable_read:
                execute_statement(conn, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            open_session_context(conn, role=role, tenant_id=tenant_id, employee_id=employee_id)
            yield conn

    def fetch_employee_notifications(self, tenant_id: str, employee_id: int) -> list[dict]:
        with (
            self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            return execute_statement(cursor, """
                SELECT id, schedule_id, version, location_id, week_start, created_at, read_at
                FROM schedule_notifications
                WHERE tenant_id = %s AND employee_id = %s
                ORDER BY created_at DESC, id
            """, (tenant_id, employee_id)).fetchall()

    def mark_employee_notification_read(self, tenant_id: str, employee_id: int, notice_id: UUID) -> dict | None:
        with (
            self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            return execute_statement(cursor, """
                UPDATE schedule_notifications SET read_at = COALESCE(read_at, clock_timestamp())
                WHERE tenant_id = %s AND employee_id = %s AND id = %s
                RETURNING id, schedule_id, version, location_id, week_start, created_at, read_at
            """, (tenant_id, employee_id, notice_id)).fetchone()

    def create_open_shift(self, tenant_id: str, actor: str, schedule_id: UUID, payload: OpenShiftCreate) -> dict:
        with self._publication_session("app_rw", tenant_id) as conn:
            return create_open_shift(conn, tenant_id, actor, schedule_id, payload)

    def post_open_shift(self, tenant_id: str, actor: str, shift_id: UUID, payload: OpenShiftPost) -> dict:
        with self._publication_session("app_rw", tenant_id) as conn:
            return post_open_shift(conn, tenant_id, actor, shift_id, payload)

    def post_solver_vacancy(self, tenant_id: str, actor: str, schedule_id: UUID, payload: OpenShiftSolverPost) -> dict:
        return self._with_claim_retry(tenant_id, post_solver_vacancy, actor, schedule_id, payload)

    def _with_claim_retry(self, tenant_id, operation, *args):
        for attempt in range(2):
            try:
                with self._publication_session("app_rw", tenant_id) as conn:
                    return operation(conn, tenant_id, *args)
            except (DeadlockDetected, SerializationFailure):
                if attempt:
                    error = PublicationError(409, "The schedule changed during the request. Please retry.")
                    error.detail["code"] = "stale_claim"
                    raise error from None

    def preview_open_shift(self, tenant_id, actor, employee, posting_id):
        return self._with_claim_retry(tenant_id, open_shift_claims.preview, actor, employee, posting_id)

    def claim_open_shift(self, tenant_id, actor, employee, posting_id, request_id, quote):
        return self._with_claim_retry(tenant_id, open_shift_claims.claim, actor, employee, posting_id, request_id, quote)

    def decide_open_shift(self, tenant_id, actor, claim_id, approve):
        return self._with_claim_retry(tenant_id, open_shift_claims.decide, actor, claim_id, approve)

    def review_open_shift_quote(self, tenant_id, actor, employee, claim_id, update=None):
        return self._with_claim_retry(tenant_id, open_shift_claims.review_pending_quote, actor, employee, claim_id, update)

    def fetch_own_open_shift_claims(self, tenant_id, actor, employee):
        with self._publication_session("app_rw", tenant_id) as conn:
            return open_shift_claims.own_claims(conn, actor, employee)

    def fetch_own_open_shift_notices(self, tenant_id, actor, employee):
        with self._publication_session("app_rw", tenant_id) as conn:
            return open_shift_claims.outcome_notices(conn, actor, employee)

    def mark_open_shift_notice_read(self, tenant_id, actor, employee, notice_id):
        with self._publication_session("app_rw", tenant_id) as conn:
            return open_shift_claims.read_outcome_notice(conn, actor, employee, notice_id)

    def fetch_open_shift_claims(self, tenant_id, actor):
        with self._publication_session("app_rw", tenant_id) as conn:
            return open_shift_claims.manager_queue(conn, actor)

    def withdraw_open_shift(self, tenant_id, actor, employee, claim_id):
        return self._with_claim_retry(tenant_id, open_shift_claims.withdraw, actor, employee, claim_id)

    def fetch_open_shifts(self, tenant_id: str, employee_id: int) -> list[dict]:
        with self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn:
            return list_open_shifts(conn)

    def check_schedule_publication(self, tenant_id: str, schedule_id: UUID) -> dict:
        with self._publication_session("app_ro", tenant_id, repeatable_read=True) as conn:
            return preflight(conn, tenant_id, schedule_id)

    def publish_schedule(self, tenant_id: str, actor: str, schedule_id: UUID, reviewed: dict | None = None) -> dict:
        with self._publication_session("app_rw", tenant_id) as conn:
            return publish(conn, tenant_id, actor, schedule_id, reviewed)

    def edit_schedule_assignment(self, tenant_id: str, actor: str, schedule_id: UUID, revision: int, **edit) -> dict:
        with self._publication_session("app_rw", tenant_id) as conn:
            return edit_assignment(conn, tenant_id, actor, schedule_id, revision, **edit)

    def fetch_schedule_versions(self, tenant_id: str, schedule_id: UUID, *, version: int | None = None) -> list[dict]:
        with self._publication_session("app_ro", tenant_id) as conn:
            return versions(conn, schedule_id, version=version)

    def fetch_employee_availability(self, tenant_id: str, employee_id: int, span: AvailabilityQuery) -> list[dict]:
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            with conn.cursor(row_factory=dict_row) as cursor:
                return execute_statement(
                    cursor,
                    f"""
                    SELECT {_AVAILABILITY_COLUMNS} FROM employee_availability
                    WHERE tenant_id = %(tenant)s AND employee_id = %(employee)s
                      AND (effective_to IS NULL OR effective_to > %(span_start)s)
                      AND CASE WHEN %(span_end)s::date IS NULL THEN effective_from <= %(span_start)s
                               ELSE effective_from < %(span_end)s END
                    ORDER BY effective_from, day_of_week, start_minute
                    """,
                    {"tenant": tenant_id, "employee": employee_id,
                     "span_start": span.effective_from, "span_end": span.effective_to},
                ).fetchall()

    def replace_employee_availability(
        self, tenant_id: str, employee_id: int, replacement: AvailabilityReplacement,
    ) -> list[dict]:
        start, end = replacement.effective_from, replacement.effective_to
        try:
            with self._pool_for_request().connection() as conn, conn.transaction():
                open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
                # Concurrent PUTs for the same employee must serialize even if the span starts empty.
                execute_statement(
                    conn, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"employee_availability:{tenant_id}:{employee_id}",),
                )
                with conn.cursor(row_factory=dict_row) as cursor:
                    previous = execute_statement(
                        cursor,
                        f"SELECT {_AVAILABILITY_COLUMNS} FROM employee_remove_availability(%s, %s)", (start, end),
                    ).fetchall()
                    rows = [
                        window.model_dump() | {"effective_from": start, "effective_to": end}
                        for window in sorted(replacement.windows, key=lambda row: (row.day_of_week, row.start_minute))
                    ]
                    preserved = []
                    for row in previous:
                        if row["effective_from"] < start:
                            preserved.append(row | {"effective_to": start})
                        if end is not None and (row["effective_to"] is None or row["effective_to"] > end):
                            preserved.append(row | {"effective_from": end})
                    if preserved or rows:
                        cursor.executemany(
                            f"""
                            INSERT INTO employee_availability (tenant_id, employee_id, {_AVAILABILITY_COLUMNS})
                            VALUES (%(tenant)s, %(employee)s, %(day_of_week)s, %(start_minute)s, %(end_minute)s,
                                    %(is_available)s, %(effective_from)s, %(effective_to)s)
                            """,
                            [row | {"tenant": tenant_id, "employee": employee_id} for row in preserved + rows],
                        )
        except ExclusionViolation as exc:
            raise AvailabilityConflict from exc
        return rows

    def create_time_off(self, tenant_id, employee_id, create):
        from . import time_off
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            return time_off.create_request(conn, employee_id, create.start_date, create.end_date, create.reason)

    def list_own_time_off(self, tenant_id, employee_id):
        from . import time_off
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            return time_off.list_own(conn, employee_id)

    def cancel_time_off(self, tenant_id, employee_id, request_id):
        from . import time_off
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_employee", tenant_id=tenant_id, employee_id=employee_id)
            return time_off.cancel_own(conn, employee_id, request_id)

    def list_time_off(self, tenant_id, status=None):
        from . import time_off
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_ro", tenant_id=tenant_id)
            return time_off.list_for_manager(conn, status)

    def decide_time_off(self, tenant_id, actor, request_id, *, approve, note):
        from . import time_off
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_rw", tenant_id=tenant_id)
            return time_off.decide(conn, request_id, actor, approve=approve, note=note)

    def fetch_credentials(self, tenant_id, employee_id, *, own=False):
        from .credentials import list_credentials

        role = "app_employee" if own else "app_ro"
        with self._publication_session(role, tenant_id, employee_id=employee_id if own else None) as conn:
            return list_credentials(conn, employee_id, own=own)

    def add_credential(self, tenant_id, employee_id, body):
        from .credentials import add_credential

        with self._publication_session("app_rw", tenant_id) as conn:
            return add_credential(conn, employee_id, body)

    def fetch_expiring_credentials(self, tenant_id, within):
        from .credentials import expiring

        with self._publication_session("app_ro", tenant_id) as conn:
            return expiring(conn, within)

    def record_punch(self, tenant_id, employee_id, body):
        from .attendance import punch

        with self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn:
            return punch(conn, employee_id, body)

    def fetch_timesheet(self, tenant_id, employee_id, week, *, clock=False):
        from .attendance import timesheet

        with self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn:
            return timesheet(conn, employee_id, week, clock=clock)

    def fetch_attendance(self, tenant_id, store, day):
        from .attendance import board

        with self._publication_session("app_ro", tenant_id) as conn:
            return board(conn, store, day)

    def correct_punch(self, tenant_id, actor, shift_id, body):
        from .attendance import correct

        with self._publication_session("app_rw", tenant_id) as conn:
            return correct(conn, shift_id, actor, body)

    def preview_correction(self, tenant_id, actor, shift_id, body):
        from .attendance import preview_correction

        with self._publication_session("app_ro", tenant_id, repeatable_read=True) as conn:
            return preview_correction(conn, shift_id, actor, body)

    def fetch_correction_chain(self, tenant_id, actor, shift_id, employee_id, punch_id):
        from .attendance import correction_chain

        with self._publication_session("app_ro", tenant_id, repeatable_read=True) as conn:
            return correction_chain(conn, shift_id, actor, employee_id, punch_id)

    def fetch_tenant_managers(self, tenant_id, employee_id):
        """Managers scheduled TODAY (venue-local) an employee may route an unscheduled clock-in to.

        The clock-in happens now, so the approver must be a manager working the current business day.
        """
        with (
            self._publication_session("app_employee", tenant_id, employee_id=employee_id) as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            return execute_statement(cursor, """
                SELECT id, email, role FROM public.list_scheduled_managers(
                    (now() AT TIME ZONE public.employee_schedule_timezone())::date
                )
            """).fetchall()

    def fetch_employees(self, tenant_id):
        """The active roster, ascending by employee_id, for manager selection lists."""
        with (
            self._publication_session("app_ro", tenant_id) as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            return execute_statement(cursor, """
                SELECT employee_id, first_name, last_name
                FROM employees
                WHERE deleted_at IS NULL AND employee_id >= 0
                ORDER BY employee_id
            """).fetchall()

    def fetch_unscheduled_approvals(self, tenant_id):
        """Pending unscheduled clock-in approval requests for the tenant (manager view)."""
        with (
            self._publication_session("app_ro", tenant_id) as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            return execute_statement(cursor, """
                SELECT a.id, a.employee_id, a.time_entry_id, a.manager_id, a.status,
                       a.created_at, a.decided_at,
                       btrim(e.first_name || ' ' || e.last_name) AS employee_name,
                       te.punched_at
                FROM unscheduled_punch_approvals a
                JOIN employees e ON (e.tenant_id, e.employee_id) = (a.tenant_id, a.employee_id)
                JOIN time_entries te
                  ON (te.tenant_id, te.employee_id, te.id) = (a.tenant_id, a.employee_id, a.time_entry_id)
                WHERE a.status = 'pending'
                ORDER BY a.created_at DESC
            """).fetchall()

    def decide_unscheduled_approval(self, tenant_id, approval_id, decision, actor):
        """Return the scoped recorded decision; the database serializes and audits transitions."""
        from psycopg.errors import InsufficientPrivilege

        from .attendance import AttendanceError

        if decision not in ("approve", "reject"):
            raise AttendanceError(422, "Invalid review decision.")
        status = "approved" if decision == "approve" else "rejected"
        try:
            with (
                self._publication_session("app_rw", tenant_id) as conn,
                conn.cursor(row_factory=dict_row) as cursor,
            ):
                rows = execute_statement(cursor, """
                    SELECT id, status, decided_at, decided_by
                    FROM public.decide_unscheduled_approval(%s, %s, %s)
                """, (approval_id, status, actor)).fetchall()
        except InsufficientPrivilege:
            raise AttendanceError(403, "Review decision is unavailable for this account.") from None
        return rows[0] if rows else None

    def evaluate_no_shows(self, tenant_id):
        from .no_show import configured_grace_minutes, evaluate

        grace = configured_grace_minutes()
        with self._publication_session("app_rw", tenant_id) as conn:
            return evaluate(conn, datetime.now(UTC), grace)

    def run_auto_logout(self, tenant_id):
        from .auto_logout import evaluate

        with self._publication_session("app_rw", tenant_id) as conn:
            return evaluate(conn, datetime.now(UTC))

    def fetch_auto_logout_alerts(self, tenant_id):
        from .auto_logout import list_alerts

        with self._publication_session("app_ro", tenant_id) as conn:
            return list_alerts(conn)

    def mark_auto_logout_alert_read(self, tenant_id, alert_id):
        from .auto_logout import mark_read

        with self._publication_session("app_rw", tenant_id) as conn:
            return mark_read(conn, alert_id)

    def fetch_cover_requests(self, tenant_id):
        from .no_show import list_cover_requests

        with self._publication_session("app_ro", tenant_id) as conn:
            return list_cover_requests(conn)

    def find_cover(self, principal, shift_id, absent_employee_id, *,
                   limit=DEFAULT_SHORTLIST, candidate_cap=DEFAULT_CANDIDATE_CAP):
        """CS-018a — rank legal cover for one published assignment, for a manager principal.

        Authorization and input validation run before any database read: ``app_ro`` scopes
        the tenant but does not make the caller a manager. The tenant is taken from the
        principal, so a request body can never select another tenant.
        """
        check_access(principal, principal.tenant_id)
        limit, candidate_cap = validate_request(shift_id, absent_employee_id, limit, candidate_cap)
        with self._publication_session("app_ro", principal.tenant_id, repeatable_read=True) as conn:
            return _find_cover(
                conn, tenant_id=principal.tenant_id, shift_id=shift_id,
                absent_employee_id=absent_employee_id, limit=limit, candidate_cap=candidate_cap,
            )

    def report_callout(self, tenant_id: str, actor: str, employee_id: int, report: CalloutReport):
        return self._with_claim_retry(tenant_id, report_callout, actor, employee_id, report)

    def fetch_stores(self, tenant_id: str) -> list[dict]:
        """Return stores visible to the signed-in tenant under RLS."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_rw", tenant_id=tenant_id)
            rows = conn.execute(
                "SELECT location_id, store_location, max_staff_on_floor, stations, profile_type, basis FROM stores"
            ).fetchall()
        return [dict(zip(_STORE_COLUMNS, row, strict=True)) for row in rows]

    def fetch_schedule(
        self, tenant_id: str, *, location_id: int, week_start: date | None, include_draft: bool = False,
    ) -> dict:
        """Read a roster and its stations, optionally preferring the latest manager draft."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_ro", tenant_id=tenant_id)
            with conn.cursor(row_factory=dict_row) as cursor:
                rows = execute_statement(
                    cursor,
                    """
                    WITH week AS (
                        SELECT id AS tenant_id, timezone,
                               COALESCE(%s::date,
                                   date_trunc('week', now() AT TIME ZONE timezone)::date) AS week_start
                        FROM tenants
                    )
                    SELECT week.timezone, week.week_start, schedule.schedule_id, schedule.status, schedule.row_version,
                           shift.shift_id, shift.start_at, shift.end_at, shift.role, shift.station_id,
                           assignment.employee_id, assignment.is_meal_break_covered,
                           NULLIF(concat_ws(' ', employee.first_name, employee.last_name), '') AS employee_name
                    FROM week
                    LEFT JOIN stores AS store
                      ON store.tenant_id = week.tenant_id AND store.location_id = %s
                    LEFT JOIN LATERAL (
                        SELECT schedule_id, status, row_version
                        FROM schedules
                        WHERE tenant_id = store.tenant_id AND location_id = store.location_id
                          AND week_start = week.week_start AND deleted_at IS NULL
                          AND (status = 'published' OR (%s AND status = 'draft'))
                        ORDER BY (status = 'draft') DESC, created_at DESC, schedule_id DESC LIMIT 1
                    ) AS schedule ON true
                    LEFT JOIN shifts AS shift
                      ON shift.tenant_id = store.tenant_id AND shift.schedule_id = schedule.schedule_id
                     AND shift.location_id = store.location_id
                    LEFT JOIN shift_assignments AS assignment
                      ON assignment.tenant_id = shift.tenant_id AND assignment.shift_id = shift.shift_id
                    LEFT JOIN employees AS employee
                      ON employee.tenant_id = assignment.tenant_id AND employee.employee_id = assignment.employee_id
                    ORDER BY shift.start_at, shift.shift_id, assignment.employee_id
                    """,
                    (week_start, location_id, include_draft),
                ).fetchall()
                stations = cursor.execute(
                    """
                    SELECT station.station_id, station.station_type, station.staffed_by_role
                    FROM stations AS station JOIN stores AS store USING (tenant_id, location_id)
                    WHERE store.location_id = %s ORDER BY station.station_id
                    """,
                    (location_id,),
                ).fetchall()

                employees = []
                if rows and rows[0]["status"] == "draft":
                    employees = execute_statement(cursor, """
                        SELECT employee_id, NULLIF(concat_ws(' ', first_name, last_name), '') AS employee_name, role
                        FROM employees WHERE tenant_id = app_current_tenant() AND deleted_at IS NULL
                        ORDER BY last_name NULLS LAST, first_name NULLS LAST, employee_id
                    """).fetchall()

        metadata = ("timezone", "week_start", "schedule_id", "status", "row_version")
        roster = {key: rows[0][key] if rows else None for key in metadata}
        roster["shifts"] = [
            {key: value for key, value in row.items() if key not in ("timezone", "week_start", "schedule_id", "row_version")}
            for row in rows
            if row["employee_id"] is not None and row["start_at"] is not None and row["end_at"] is not None
        ]
        roster["stations"] = stations
        if roster["status"] == "draft":
            roster["employees"] = employees
        return roster

    def fetch_shift_rule_evals(self, tenant_id: str, shift_id: UUID, *, include_draft: bool = False) -> list[dict]:
        """Read evidence for a shift in a visible schedule."""
        with self._pool_for_request().connection() as conn, conn.transaction():
            open_session_context(conn, role="app_ro", tenant_id=tenant_id)
            with conn.cursor(row_factory=dict_row) as cursor:
                return execute_statement(
                    cursor,
                    """
                    SELECT log.rule_id, log.result, log.premium_cost_usd, log.notes AS reason, log.agent
                    FROM rule_eval_log AS log
                    JOIN shifts AS shift USING (tenant_id, shift_id)
                    JOIN schedules AS schedule
                      ON schedule.tenant_id = shift.tenant_id AND schedule.schedule_id = shift.schedule_id
                    JOIN stores AS store
                      ON store.tenant_id = schedule.tenant_id AND store.location_id = schedule.location_id
                    WHERE log.shift_id = %s AND (schedule.status = 'published' OR (%s AND schedule.status = 'draft'))
                    ORDER BY log.rule_id, log.evaluated_at, log.eval_id
                    """,
                    (shift_id, include_draft),
                ).fetchall()
