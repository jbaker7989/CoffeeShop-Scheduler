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

SHIFT_CAP_HOURS = 8
MEAL_BREAK_MINUTES = 30
MEAL_START_HOURS = 4  # unpaid meal begins mid-stint

# An abandoned stint: a clock-in older than the 8h cap with no effective clock-out after it in
# the same employee/shift stream (NULL identifies the unlinked stream). Once the sweep inserts
# the clock-out it is no longer detected (idempotent across runs).
_OPEN_STINTS = """
    SELECT te.id, te.employee_id, te.shift_id, te.punched_at
    FROM time_entries te
    WHERE te.tenant_id = public.app_current_tenant()
      AND te.kind = 'clock_in' AND te.punched_at <= %(cutoff)s
      AND NOT EXISTS (
          SELECT 1 FROM time_entries replacement
          WHERE replacement.tenant_id = te.tenant_id AND replacement.employee_id = te.employee_id
            AND replacement.corrected_from = te.id)
      AND NOT EXISTS (
          SELECT 1 FROM time_entries x
          WHERE x.tenant_id = te.tenant_id AND x.employee_id = te.employee_id
            AND x.shift_id IS NOT DISTINCT FROM te.shift_id
            AND x.kind = 'clock_out' AND x.punched_at >= te.punched_at
            AND NOT EXISTS (
                SELECT 1 FROM time_entries replacement
                WHERE replacement.tenant_id = x.tenant_id AND replacement.employee_id = x.employee_id
                  AND replacement.corrected_from = x.id))
    ORDER BY te.employee_id, te.punched_at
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
    from .attendance import lock_attendance

    cutoff = now - timedelta(hours=SHIFT_CAP_HOURS)
    meal = _needs_meal_break(conn)
    count = 0
    observed = _rows(conn, _OPEN_STINTS, {"cutoff": cutoff})
    # Sorted employee locks avoid two sweeps taking the same set in reverse order.
    for employee_id in sorted({row["employee_id"] for row in observed}):
        with conn.transaction():
            lock_attendance(conn, employee_id)
            current = _rows(conn, _OPEN_STINTS, {"cutoff": cutoff})
            for stint in (row for row in current if row["employee_id"] == employee_id):
                _close_stint(conn, stint, meal)
                count += 1
    return {"auto_logged_out": count}


def _close_stint(conn, stint, meal):
    employee_id, shift_id, clock_in = stint["employee_id"], stint["shift_id"], stint["punched_at"]
    logout_at = clock_in + timedelta(hours=SHIFT_CAP_HOURS)
    with conn.transaction():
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
