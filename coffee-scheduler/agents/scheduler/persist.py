"""Persist a store's decoded weekly schedule and its compliance evidence atomically."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from compliance import engine, site_supervision
from data_access.session import execute_statement, open_session_context
from data_access.soft_delete import soft_delete

from .runner import ScheduleOutput
from .shifts import shift_instant


def persist_schedule(
    conn, output: ScheduleOutput, *, tenant_id: str | UUID, location_id: int,
    week_start: date, status: str = "published", solver_version: str,
) -> UUID:
    """Persist a draft or replace a legacy demo publication in a scoped transaction."""
    if status not in {"draft", "published"}:
        raise ValueError("schedule persistence requires draft or published status")
    tenant_id = str(UUID(str(tenant_id)))
    with conn.transaction():
        prior_role, prior_tenant = conn.execute(
            "SELECT current_setting('role'), current_setting('app.tenant_id', true)"
        ).fetchone()
        open_session_context(conn, role="app_rw", tenant_id=tenant_id)
        if status == "published":
            week_key = f"schedule-week:{tenant_id}:{week_start.isoformat()}"
            execute_statement(conn, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (week_key,))
        # A stable lock also serializes the first insert when there is no prior row to lock.
        key = f"schedule:{tenant_id}:{location_id}:{week_start.isoformat()}"
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
        execute_statement(conn, "SELECT public.lock_schedule_evidence(%s)", (tenant_id,))
        row = conn.execute("SELECT timezone FROM tenants").fetchone()
        if row is None:
            raise ValueError("tenant timezone is unavailable")
        zone = ZoneInfo(row[0])
        if conn.execute("SELECT 1 FROM stores WHERE location_id = %s", (location_id,)).fetchone() is None:
            raise ValueError("schedule location is not visible to the tenant")

        week_end = week_start + timedelta(days=7)
        spans = defaultdict(list)
        shifts = []
        for shift in output.shifts:
            if not week_start <= shift.day < week_end:
                continue
            start = shift_instant(shift.day, shift.start_hour, zone)
            end = shift_instant(shift.day, shift.end_hour, zone)
            if end <= start:
                raise ValueError("shift end must be after shift start")
            spans[shift.employee_id].append(engine.ShiftSpan(start, end, worked=False))
            shifts.append((shift, start, end))

        issues = site_supervision.issues_for_week(conn, tenant_id, location_id, week_start, zone, [
            {"employee_id": shift.employee_id, "location_id": shift.location_id, "start_at": start, "end_at": end}
            for shift, start, end in shifts if shift.location_id == location_id
        ])
        if issues:
            raise engine.ComplianceUnavailable(f"{site_supervision.RULE_ID}: {issues[0]['reason']}")

        prior_ids = [
            row[0] for row in execute_statement(
                conn,
                "UPDATE schedules SET status = 'superseded' WHERE location_id = %s AND week_start = %s "
                "AND status = %s RETURNING schedule_id", (location_id, week_start, status),
            )
        ]
        if prior_ids:
            soft_delete(conn, "schedules", tenant_id=tenant_id, where=("schedule_id = ANY(%s)", (prior_ids,)),
                        actor_id=None)
        schedule_id = conn.execute(
            "INSERT INTO schedules (tenant_id, location_id, week_start, status, solver_version) "
            "VALUES (%s,%s,%s,%s,%s) RETURNING schedule_id",
            (tenant_id, location_id, week_start, status, solver_version),
        ).fetchone()[0]

        certificates = dict(conn.execute("SELECT employee_id, food_protection_cert FROM employees"))
        snapshots = {}
        for shift, start, end in shifts:
            if shift.location_id != location_id:
                continue
            shift_id = conn.execute(
                "INSERT INTO shifts (tenant_id, schedule_id, location_id, station_id, start_at, end_at, role) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING shift_id",
                (tenant_id, schedule_id, location_id, shift.station_id, start, end, shift.role),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO shift_assignments (tenant_id, shift_id, employee_id, is_meal_break_covered) "
                "VALUES (%s,%s,%s,%s)", (tenant_id, shift_id, shift.employee_id, shift.is_meal_break_covered),
            )
            # Crew members must cover the full proposal interval. The decoded output carries no break times.
            crew = {
                peer.employee_id for peer, peer_start, peer_end in shifts
                if peer.location_id == location_id and peer_start <= start and end <= peer_end
            }
            proposal = engine.Proposal(
                tenant_id=tenant_id, location_id=location_id, employee_id=shift.employee_id, role=shift.role,
                start_at=start, end_at=end, breaks=[], week_start=week_start,
                week_shifts=spans[shift.employee_id], week_complete=True,
                crew=[engine.CrewMember(employee_id, bool(certificates[employee_id])) for employee_id in sorted(crew)],
                crew_complete=True, shift_id=str(shift_id), schedule_id=str(schedule_id),
            )
            if shift.employee_id not in snapshots:
                snapshot = engine.load_scoped_snapshot(conn, proposal)
                snapshots[shift.employee_id] = replace(snapshot, rules=tuple(
                    rule for rule in snapshot.rules
                    if (rule.rule_id, rule.metric) != (site_supervision.RULE_ID, site_supervision.METRIC)
                ))
            engine.evaluate(proposal, snapshot=snapshots[shift.employee_id], persist=True, log=None, conn=conn)
        # Releasing a savepoint preserves SET LOCAL values until the outer transaction ends.
        conn.execute(
            "SELECT set_config('role', %s, true), set_config('app.tenant_id', %s, true)",
            (prior_role, prior_tenant or ""),
        )
        return schedule_id
