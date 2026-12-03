"""Evaluate no-shows and read cover requests within a tenant session."""

import os
from datetime import datetime

from .attendance import PUBLISHED_ASSIGNMENTS, AttendanceError, _query, _timezone

DEFAULT_GRACE_MINUTES = 15
MAX_GRACE_MINUTES = 2**31 - 1
COVER_REQUEST_LIMIT = 200

_CLOCK_IN_EXISTS = """
    EXISTS (
        SELECT 1 FROM public.time_entries p
        WHERE p.tenant_id = a.tenant_id AND p.shift_id = a.shift_id AND p.employee_id = a.employee_id
          AND p.kind = 'clock_in' AND p.punched_at <= %(now)s
    )
"""


def configured_grace_minutes() -> int:
    try:
        minutes = int(os.environ.get("NO_SHOW_GRACE_MINUTES", str(DEFAULT_GRACE_MINUTES)))
        if 0 <= minutes <= MAX_GRACE_MINUTES:
            return minutes
    except ValueError:
        pass
    raise AttendanceError(503, "The no-show grace period is misconfigured.")


def evaluate(conn, now: datetime, grace_minutes: int = DEFAULT_GRACE_MINUTES) -> dict[str, int]:
    """Record and reconcile no-shows atomically as of an injected instant."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    if type(grace_minutes) is not int or not 0 <= grace_minutes <= MAX_GRACE_MINUTES:
        raise ValueError("grace_minutes must be a nonnegative integer within the PostgreSQL integer range")

    zone = _timezone(conn, employee=False)

    # An open request establishes that no clock-in was visible at detection.
    # Checking again also catches a backdated punch or a punch committed during a concurrent evaluation.
    counts, = _query(conn, f"""
        WITH resolved AS (
            UPDATE public.shift_cover_requests a
            SET status = 'resolved', resolved_at = %(now)s, resolution = 'late_clock_in'
            WHERE a.tenant_id = public.app_current_tenant()
              AND a.status = 'open' AND a.reason = 'no_show' AND a.detected_at < %(now)s
              AND {_CLOCK_IN_EXISTS}
            RETURNING 1
        ), detected AS (
            INSERT INTO public.shift_cover_requests (tenant_id, shift_id, employee_id, detected_at)
            SELECT a.tenant_id, a.shift_id, a.employee_id, %(now)s
            FROM ({PUBLISHED_ASSIGNMENTS}) a
            WHERE a.start_at < %(now)s - make_interval(mins => %(grace)s)
              AND NOT {_CLOCK_IN_EXISTS}
              AND NOT EXISTS (
                  SELECT 1 FROM public.time_off_requests leave
                  WHERE leave.tenant_id = a.tenant_id AND leave.employee_id = a.employee_id
                    AND leave.status = 'approved' AND leave.decided_at <= %(now)s
                    AND (a.start_at AT TIME ZONE %(zone)s)::date BETWEEN leave.start_date AND leave.end_date
              )
            ORDER BY a.shift_id, a.employee_id
            ON CONFLICT (tenant_id, shift_id, employee_id) WHERE status <> 'cancelled' DO NOTHING
            RETURNING 1
        )
        SELECT (SELECT count(*) FROM detected) AS detected, (SELECT count(*) FROM resolved) AS resolved
    """, {"now": now, "grace": grace_minutes, "zone": zone.key})
    return counts


def list_cover_requests(conn) -> dict:
    """Return recent tenant requests, showing assignments still needing cover first."""
    zone = _timezone(conn, employee=False)
    rows = _query(conn, """
        SELECT r.id, r.shift_id, r.employee_id, r.reason, r.status, r.detected_at, r.resolved_at, r.resolution,
               s.location_id, s.start_at, e.first_name, e.last_name
        FROM public.shift_cover_requests r
        JOIN public.shifts s USING (tenant_id, shift_id)
        JOIN public.employees e USING (tenant_id, employee_id)
        WHERE r.tenant_id = public.app_current_tenant()
        ORDER BY (r.status = 'open') DESC, r.detected_at DESC, r.id
        LIMIT %s
    """, (COVER_REQUEST_LIMIT + 1,))
    return {"requests": rows[:COVER_REQUEST_LIMIT], "truncated": len(rows) > COVER_REQUEST_LIMIT, "timezone": zone.key}
