"""8-hour auto-logout sweep.

An employee who clocks in and never clocks out is clocked out automatically at the 8-hour cap. For a
jurisdiction that mandates a meal period (New York here), an unpaid 30-minute meal break is inserted
mid-stint. Every generated punch carries ``source = 'system'`` so reports can show it as "Auto Logout",
and a manager alert is recorded. Idempotent: once a stint is closed it is no longer detected.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from psycopg.rows import dict_row

from data_access.session import execute_statement

from .attendance import lock_attendance

SHIFT_CAP_HOURS = 8
MEAL_BREAK_MINUTES = 30
MEAL_START_HOURS = 4  # unpaid meal begins mid-stint

# Only effective punches count (BUG-102): a punch a manager corrected is superseded by its
# replacement, so the cap runs from the replacement clock-in and a superseded clock-out no longer
# closes a stint. Mirrors the effective-punch rule the attendance calculation uses.
_EFFECTIVE = """
    NOT EXISTS (
        SELECT 1 FROM time_entries replacement
        WHERE replacement.tenant_id = {alias}.tenant_id AND replacement.employee_id = {alias}.employee_id
          AND replacement.corrected_from = {alias}.id)
"""

# An abandoned stint: an effective clock-in older than the 8h cap with NO effective clock-out after
# it. Once the sweep inserts the clock-out it is no longer detected (idempotent across runs).
_OPEN = f"""
    te.tenant_id = public.app_current_tenant()
      AND te.kind = 'clock_in' AND te.punched_at <= %(cutoff)s AND {_EFFECTIVE.format(alias="te")}
      AND NOT EXISTS (
          SELECT 1 FROM time_entries x
          WHERE x.tenant_id = te.tenant_id AND x.employee_id = te.employee_id
            AND x.kind = 'clock_out' AND x.punched_at >= te.punched_at AND {_EFFECTIVE.format(alias="x")})
"""

_OPEN_STINTS = f"""
    SELECT te.id, te.employee_id, te.shift_id, te.punched_at
    FROM time_entries te
    WHERE {_OPEN}
    ORDER BY te.employee_id, te.punched_at
"""

# Re-read one stint after taking the employee's attendance lock. A correction or clock-out that
# committed after the scan supersedes or closes it, and no clock-out may then be inserted.
_STILL_OPEN = f"""
    SELECT te.id, te.employee_id, te.shift_id, te.punched_at
    FROM time_entries te
    WHERE {_OPEN} AND te.employee_id = %(employee)s AND te.id = %(id)s
"""

_INSERT_PUNCH = """
    INSERT INTO time_entries (tenant_id, employee_id, id, shift_id, kind, punched_at, source)
    VALUES (public.app_current_tenant(), %s, gen_random_uuid(), %s, %s, %s, 'system')
    RETURNING id
"""


def _rows(conn, sql, params):
    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(cursor, sql, params).fetchall()


def _needs_meal_break(conn) -> bool:
    rows = _rows(conn, "SELECT jurisdiction FROM tenants WHERE id = public.app_current_tenant()", ())
    jurisdiction = (rows[0]["jurisdiction"] or "") if rows else ""
    return jurisdiction.upper().startswith("NY")


def evaluate(conn, now: datetime) -> dict:
    """Close every abandoned stint older than the 8h cap. Returns ``{"auto_logged_out": n}``."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    cutoff = now - timedelta(hours=SHIFT_CAP_HOURS)
    meal = _needs_meal_break(conn)
    count = 0
    for scanned in _rows(conn, _OPEN_STINTS, {"cutoff": cutoff}):
        with conn.transaction():
            # Same lock identity as employee punches and corrections (CS-111), so a reviewed
            # correction cannot be approved against a stream the sweep is changing.
            lock_attendance(conn, scanned["employee_id"])
            current = _rows(conn, _STILL_OPEN,
                            {"cutoff": cutoff, "employee": scanned["employee_id"], "id": scanned["id"]})
            if not current:
                continue
            stint, = current
            employee_id, shift_id, clock_in = stint["employee_id"], stint["shift_id"], stint["punched_at"]
            logout_at = clock_in + timedelta(hours=SHIFT_CAP_HOURS)
            if meal:
                meal_start = clock_in + timedelta(hours=MEAL_START_HOURS)
                _rows(conn, _INSERT_PUNCH, (employee_id, shift_id, "break_start", meal_start))
                _rows(conn, _INSERT_PUNCH,
                      (employee_id, shift_id, "break_end", meal_start + timedelta(minutes=MEAL_BREAK_MINUTES)))
            out = _rows(conn, _INSERT_PUNCH, (employee_id, shift_id, "clock_out", logout_at))
            _rows(conn, """
                INSERT INTO auto_logout_alerts
                    (tenant_id, employee_id, clock_in_id, clock_out_id, auto_logout_at)
                VALUES (public.app_current_tenant(), %s, %s, %s, %s)
                ON CONFLICT (tenant_id, clock_out_id) DO NOTHING
                RETURNING id
            """, (employee_id, stint["id"], out[0]["id"], logout_at))
        count += 1
    return {"auto_logged_out": count}


def list_alerts(conn) -> dict:
    alerts = _rows(conn, """
        SELECT a.id, a.employee_id, a.clock_out_id, a.auto_logout_at, a.created_at, a.read_at,
               btrim(e.first_name || ' ' || e.last_name) AS employee_name
        FROM auto_logout_alerts a
        JOIN employees e ON (e.tenant_id, e.employee_id) = (a.tenant_id, a.employee_id)
        ORDER BY a.created_at DESC
    """, ())
    return {"alerts": alerts}


def mark_read(conn, alert_id) -> dict | None:
    rows = _rows(conn, """
        UPDATE auto_logout_alerts SET read_at = COALESCE(read_at, clock_timestamp())
        WHERE id = %s RETURNING id, read_at
    """, (alert_id,))
    return rows[0] if rows else None
