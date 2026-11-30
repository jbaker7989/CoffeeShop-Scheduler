"""CS-082 credential operations on a caller-scoped transaction."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.errors import ExclusionViolation
from psycopg.rows import dict_row

from compliance.expiry import upcoming_expiry_warning
from data_access.session import execute_statement

from .credentials_request import CredentialCreate

_COLUMNS = "id, employee_id, credential_type, valid_from, valid_to, document_reference, created_at"


class CredentialError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _today(conn, *, employee: bool = False, now: datetime | None = None):
    sql = (
        "SELECT public.employee_schedule_timezone()" if employee
        else "SELECT timezone FROM tenants WHERE id = public.app_current_tenant()"
    )
    row = execute_statement(conn, sql).fetchone()
    if not row or row[0] is None:
        raise CredentialError(403, "Credentials are unavailable for this account.")
    try:
        zone = ZoneInfo(row[0])
    except (ValueError, ZoneInfoNotFoundError):
        raise CredentialError(503, "The tenant timezone is unavailable.") from None
    return (now or datetime.now(UTC)).astimezone(zone).date()


def _with_expiry(row, today):
    end = row["valid_to"]
    days = (end - today).days if end is not None else None
    warning = None
    if days is not None and days <= 0:
        warning = f"Expired on {end}"
    elif row["valid_from"] <= today:
        warning = upcoming_expiry_warning(days)
    return row | {"days_until_expiry": days, "warning": warning}


def list_credentials(conn, employee_id: int, *, own: bool) -> list[dict]:
    today = _today(conn, employee=own)
    with conn.cursor(row_factory=dict_row) as cursor:
        employee = execute_statement(cursor, """
            SELECT employee_id FROM employees
            WHERE tenant_id = public.app_current_tenant() AND employee_id = %s AND deleted_at IS NULL
        """, (employee_id,)).fetchone()
        if employee is None:
            raise CredentialError(404, "Employee was not found.")
        rows = execute_statement(cursor, f"""
            SELECT {_COLUMNS} FROM employee_credentials
            WHERE tenant_id = public.app_current_tenant() AND employee_id = %s
            ORDER BY credential_type, valid_from DESC, id
        """, (employee_id,)).fetchall()
    return [_with_expiry(row, today) for row in rows]


def add_credential(conn, employee_id: int, body: CredentialCreate) -> dict:
    with conn.cursor(row_factory=dict_row) as cursor:
        try:
            row = execute_statement(cursor, f"""
                INSERT INTO employee_credentials
                    (tenant_id, employee_id, credential_type, valid_from, valid_to, document_reference)
                SELECT tenant_id, employee_id, %s, %s, %s, %s
                FROM employees
                WHERE tenant_id = public.app_current_tenant() AND employee_id = %s AND deleted_at IS NULL
                RETURNING {_COLUMNS}
            """, (body.credential_type, body.valid_from, body.valid_to, body.document_reference, employee_id)).fetchone()
        except ExclusionViolation as exc:
            if exc.diag.constraint_name != "employee_credentials_no_overlap":
                raise
            raise CredentialError(409, "This credential overlaps an existing credential of the same type.") from None
    if row is None:
        raise CredentialError(404, "Employee was not found.")
    return row


def expiring(conn, within: int, *, now: datetime | None = None) -> dict:
    today = _today(conn, now=now)
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = execute_statement(cursor, """
            SELECT c.id, c.employee_id, c.credential_type, c.valid_from, c.valid_to, c.created_at,
                   e.first_name, e.last_name
            FROM employee_credentials c
            JOIN employees e USING (tenant_id, employee_id)
            WHERE c.tenant_id = public.app_current_tenant() AND e.deleted_at IS NULL
              AND c.valid_from <= %s AND c.valid_to > %s AND c.valid_to <= %s
            ORDER BY c.valid_to, c.employee_id, c.credential_type, c.id
        """, (today, today, today + timedelta(days=within))).fetchall()
    return {"today": today, "credentials": [_with_expiry(row, today) for row in rows]}
