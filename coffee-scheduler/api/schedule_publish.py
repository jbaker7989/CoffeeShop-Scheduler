"""Atomic publication and live compliance checks for a stored draft."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from compliance import engine, site_supervision
from data_access.session import execute_statement


class PublicationError(Exception):
    def __init__(self, status: int, message: str, issues: list[dict] | None = None):
        super().__init__(message)
        self.status = status
        self.detail = {"message": message, "issues": issues or []}


def check_assignments(
    conn, tenant_id, schedule_id, week, location, posted_on, rows, other_shifts=None, *,
    changed_assignment=None, only_changed=False, premiums=None, require_verified=False, site_checked=False,
):
    """Use the solver adapter's canonical judge with the actual week and crew."""
    by_employee = defaultdict(list)
    snapshots = {}
    issues = []
    for row in rows:
        start, end = row["start_at"], row["end_at"]
        if row["location_id"] != location or row["role"] is None or start is None or end is None or end <= start:
            issues.append(_issue(row, "assignment", "Shift has an invalid store, role, or time span."))
        else:
            by_employee[row["employee_id"]].append(row)
    if issues:
        return issues

    for employee, assignments in by_employee.items():
        outside = other_shifts.get(employee, ()) if other_shifts is not None else ()
        spans = [*outside, *(engine.ShiftSpan(r["start_at"], r["end_at"]) for r in assignments)]
        latest_end = None
        for row in sorted(assignments, key=lambda item: item["start_at"]):
            start, end = row["start_at"], row["end_at"]
            changed = (row["shift_id"], employee) == changed_assignment
            if only_changed and not changed:
                latest_end = end if latest_end is None else max(latest_end, end)
                continue
            if (latest_end is not None and start < latest_end) or any(
                span.start < end and start < span.end for span in outside
            ):
                issues.append(_issue(row, "overlap", "The employee has overlapping assignments."))
            latest_end = end if latest_end is None else max(latest_end, end)
            # Coverage flags are not scheduled break intervals. With no recorded breaks,
            # a binding meal rule must refuse a draft that requires a break.
            crew = {
                r["employee_id"]: bool(r["food_protection_cert"])
                for r in rows
                if r["start_at"] <= start and end <= r["end_at"]
            }
            proposal = engine.Proposal(
                tenant_id=tenant_id,
                location_id=location,
                employee_id=employee,
                role=row["role"],
                start_at=start,
                end_at=end,
                breaks=[],
                week_start=week,
                week_shifts=spans,
                week_complete=True,
                crew=[engine.CrewMember(e, crew[e]) for e in sorted(crew)],
                crew_complete=True,
                posted_on=posted_on,
                schedule_change=changed,
                shift_id=str(row["shift_id"]),
                schedule_id=str(schedule_id),
                # CS-021c: the persisted station identity lets the minor-occupation rule consult
                # source-bound duty/equipment evidence; absent evidence keeps the role-title path.
                assignment_stations=(str(row["station_id"]),) if row.get("station_id") else None,
            )
            try:
                if employee not in snapshots:
                    loaded = engine.load_scoped_snapshot(conn, proposal)
                    if site_checked:
                        loaded = replace(loaded, rules=tuple(
                            rule for rule in loaded.rules
                            if (rule.rule_id, rule.metric) != (site_supervision.RULE_ID, site_supervision.METRIC)
                        ))
                    snapshots[employee] = loaded
                snapshot = snapshots[employee]
                day = start.astimezone(ZoneInfo(snapshot.timezone)).date()
                if not week <= day < week + timedelta(days=7):
                    issues.append(_issue(row, "schedule_week", "Shift starts outside the schedule week."))
                    continue
                result = engine.evaluate(proposal, snapshot=snapshot)
                if require_verified and not result.claims_legal_accuracy:
                    issues.append(_issue(row, "legality", "Applicable compliance evidence is unverified."))
                if changed and premiums is not None:
                    premiums.extend(engine.incremental_claim_premiums(snapshot, proposal, result))
                failures = (
                    [rule for rule in result.binding if rule.result == "FAIL"]
                    if changed_assignment is not None else result.hard_failures
                )
                issues.extend(_issue(row, "legality", rule.reason, rule.rule_id) for rule in failures)
                issues.extend(
                    _issue(row, "legality", rule.reason, rule.rule_id)
                    for rule in result.results
                    if rule.enforcement == "HARD" and rule.result == "WARN"
                )
            except engine.ComplianceError as exc:
                issues.append(_issue(row, "legality", str(exc)))
            except (ValueError, TypeError, ZoneInfoNotFoundError):
                issues.append(_issue(row, "legality", "The assignment is missing valid compliance inputs."))
    return issues


def _issue(row, group, reason, rule_id=None):
    return {
        "group": group,
        "rule_id": rule_id,
        "reason": reason,
        "shift_id": str(row["shift_id"]),
        "employee_id": row["employee_id"],
    }


def _target(conn, schedule_id: UUID, *, lock: bool = False, draft_revision: bool = False):
    revision_column = ", row_version" if draft_revision else ""
    with conn.cursor(row_factory=dict_row) as cursor:
        row = execute_statement(
            cursor,
            f"""
            SELECT schedule_id, location_id, week_start, status, version, published_at, published_by{revision_column}
            FROM schedules WHERE tenant_id = app_current_tenant() AND schedule_id = %s AND deleted_at IS NULL
        """
            + (" FOR UPDATE" if lock else ""),
            (schedule_id,),
        ).fetchone()
    if row is None:
        raise PublicationError(404, "Schedule not found.")
    if row["location_id"] is None or row["week_start"] is None:
        raise PublicationError(409, "The schedule requires a store and week.")
    return row


def _assignments(conn, schedule_id):
    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(
            cursor,
            """
            SELECT sh.shift_id, sh.location_id, sh.start_at, sh.end_at, sh.role, sh.station_id,
                   a.employee_id, a.is_meal_break_covered, e.food_protection_cert, e.is_key_holder, e.skill_level
            FROM shifts sh
            JOIN shift_assignments a USING (tenant_id, shift_id)
            LEFT JOIN employees e ON (e.tenant_id, e.employee_id) = (a.tenant_id, a.employee_id)
            WHERE sh.tenant_id = app_current_tenant() AND sh.schedule_id = %s
              AND sh.deleted_at IS NULL AND a.deleted_at IS NULL
            ORDER BY sh.start_at, sh.shift_id, a.employee_id
        """,
            (schedule_id,),
        ).fetchall()


def _live(conn, target):
    return execute_statement(
        conn,
        """
        SELECT schedule_id, version FROM schedules
        WHERE tenant_id = app_current_tenant() AND location_id = %s AND week_start = %s
          AND status = 'published' AND deleted_at IS NULL
    """,
        (target["location_id"], target["week_start"]),
    ).fetchone()


def _check(conn, tenant_id, target, rows, now, **options):
    timezone = execute_statement(
        conn,
        "SELECT timezone FROM tenants WHERE id = app_current_tenant()",
    ).fetchone()
    try:
        zone = ZoneInfo(timezone[0])
        posted_on = now.astimezone(zone).date()
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise PublicationError(409, "The tenant timezone is unavailable.") from None
    other_shifts = defaultdict(list)
    for employee, start, end in execute_statement(
        conn,
        """
        SELECT a.employee_id, sh.start_at, sh.end_at
        FROM schedules s JOIN shifts sh USING (tenant_id, schedule_id)
        JOIN shift_assignments a USING (tenant_id, shift_id)
        WHERE s.tenant_id = app_current_tenant() AND s.location_id <> %s AND s.week_start = %s
          AND s.status = 'published' AND s.deleted_at IS NULL
          AND sh.deleted_at IS NULL AND a.deleted_at IS NULL AND a.employee_id = ANY(%s::integer[])
    """,
        (target["location_id"], target["week_start"], sorted({row["employee_id"] for row in rows})),
    ):
        if start is None or end is None or end.astimezone(UTC) <= start.astimezone(UTC):
            raise PublicationError(409, "An employee has an invalid shift in another published store schedule.")
        other_shifts[employee].append(engine.ShiftSpan(start.astimezone(UTC), end.astimezone(UTC)))
    site_issues = site_supervision.issues_for_week(
        conn, tenant_id, target["location_id"], target["week_start"], zone, rows,
    )
    if site_issues:
        return site_issues
    return check_assignments(
        conn,
        tenant_id,
        target["schedule_id"],
        target["week_start"],
        target["location_id"],
        posted_on,
        rows,
        other_shifts,
        site_checked=True,
        **options,
    )


def preflight(conn, tenant_id: str, schedule_id: UUID) -> dict:
    target = _target(conn, schedule_id)
    if target["status"] != "draft":
        raise PublicationError(409, "Only a draft can be checked for publication.")
    issues = _check(
        conn,
        tenant_id,
        target,
        _assignments(conn, schedule_id),
        execute_statement(
            conn,
            "SELECT transaction_timestamp()",
        ).fetchone()[0],
    )
    return {"can_publish": not issues, "issues": issues}


def _snapshot(rows):
    return [
        {
            "shift_id": str(row["shift_id"]),
            "employee_id": row["employee_id"],
            "location_id": row["location_id"],
            "start_at": row["start_at"].astimezone(UTC).isoformat(),
            "end_at": row["end_at"].astimezone(UTC).isoformat(),
            "role": row["role"],
            "station_id": row["station_id"],
            "is_meal_break_covered": row["is_meal_break_covered"],
        }
        for row in rows
    ]


def _business_fields(row):
    return tuple(sorted((key, value) for key, value in row.items() if key != "shift_id"))


def assignment_diff(previous, current):
    """Ignore storage IDs for unchanged shifts. Retain before/after for edited assignments."""
    old = {(r["shift_id"], r["employee_id"]): r for r in previous}
    new = {(r["shift_id"], r["employee_id"]): r for r in current}
    changed = [{"before": row, "after": new[key]} for key, row in old.items() if key in new and row != new[key]]

    def unmatched(left, right):
        matches = Counter(_business_fields(row) for key, row in right.items() if key not in left)
        result = []
        for key, row in left.items():
            if key not in right:
                fields = _business_fields(row)
                if matches[fields]:
                    matches[fields] -= 1
                else:
                    result.append(row)
        return result

    return {"added": unmatched(new, old), "removed": unmatched(old, new), "changed": changed}


def _audit(conn, schedule_id, actor, changed):
    execute_statement(conn, "SELECT public.record_schedule_publish(%s, %s, %s)", (schedule_id, actor, changed))


def lock_store_week(conn, tenant_id, target):
    # Employees can work in multiple stores. Serialize the tenant week so the second
    # publication validates against the first one's shifts before adding more hours.
    week_key = f"schedule-week:{tenant_id}:{target['week_start'].isoformat()}"
    execute_statement(conn, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (week_key,))
    # Same lock key as the solver persistence path, including the first publication.
    key = f"schedule:{tenant_id}:{target['location_id']}:{target['week_start'].isoformat()}"
    execute_statement(conn, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
    execute_statement(conn, "SELECT public.lock_schedule_evidence(%s)", (tenant_id,))


def publish(conn, tenant_id: str, actor: str, schedule_id: UUID) -> dict:
    target = _target(conn, schedule_id)
    seen_live = _live(conn, target)
    lock_store_week(conn, tenant_id, target)
    locked = _target(conn, schedule_id, lock=True)
    if (locked["location_id"], locked["week_start"]) != (target["location_id"], target["week_start"]):
        raise PublicationError(409, "The draft moved to a different store or week. Retry publication.")
    target = locked
    if target["status"] == "published":
        _audit(conn, schedule_id, actor, False)
        return {**target, "changed": False}
    if target["status"] != "draft":
        raise PublicationError(409, "Only a draft can be published.")

    live = _live(conn, target)
    if live != seen_live:
        raise PublicationError(409, "The live schedule changed. Review it and retry publication.")
    now = execute_statement(conn, "SELECT clock_timestamp()").fetchone()[0]
    rows = _assignments(conn, schedule_id)
    issues = _check(conn, tenant_id, target, rows, now)
    if issues:
        raise PublicationError(409, "Publication blocked by schedule checks.", issues)

    current_snapshot = _snapshot(rows)
    history = versions(conn, schedule_id, limit=1)
    previous = history[0] if history else None
    if live and (previous is None or previous["schedule_id"] != live[0]):
        # Pre-0030 publications have no immutable snapshot. Capture their visible assignments
        # as the comparison baseline without fabricating an actor or publish timestamp.
        baseline = _snapshot(
            [row for row in _assignments(conn, live[0]) if row["start_at"] is not None and row["end_at"] is not None]
        )
    else:
        baseline = previous["snapshot"] if previous else []
    version = max(previous["version"] if previous else 0, live[1] if live else 0) + 1
    if live and Counter(map(_business_fields, baseline)) == Counter(map(_business_fields, current_snapshot)):
        same = _target(conn, live[0])
        _audit(conn, live[0], actor, False)
        return {**same, "changed": False}

    execute_statement(
        conn,
        """
        UPDATE schedules SET status = 'superseded'
        WHERE tenant_id = app_current_tenant() AND location_id = %s AND week_start = %s AND status = 'published'
    """,
        (target["location_id"], target["week_start"]),
    )
    write_publication(conn, target, actor, now, version, baseline, current_snapshot)
    _audit(conn, schedule_id, actor, True)
    return {
        **target,
        "status": "published",
        "version": version,
        "published_at": now,
        "published_by": actor,
        "changed": True,
    }


def write_publication(conn, target, actor, now, version, baseline, current_snapshot):
    """Write an already-validated schedule revision and its durable employee notifications."""
    schedule_id = target["schedule_id"]
    diff = assignment_diff(baseline, current_snapshot) if version > 1 else None
    execute_statement(
        conn,
        """
        UPDATE schedules SET status = 'published', version = %s, published_at = %s, published_by = %s
        WHERE tenant_id = app_current_tenant() AND schedule_id = %s
    """,
        (version, now, actor, schedule_id),
    )
    execute_statement(
        conn,
        """
        INSERT INTO schedule_versions (tenant_id, schedule_id, version, published_at, published_by, snapshot, diff)
        VALUES (app_current_tenant(), %s, %s, %s, %s, %s, %s)
    """,
        (schedule_id, version, now, actor, Jsonb(current_snapshot), Jsonb(diff) if diff is not None else None),
    )
    execute_statement(
        conn,
        """
        INSERT INTO schedule_notifications (tenant_id, schedule_id, version, employee_id, location_id, week_start, created_at)
        SELECT app_current_tenant(), %s, %s, employee, %s, %s, %s FROM unnest(%s::integer[]) AS affected(employee)
        ON CONFLICT (tenant_id, schedule_id, version, employee_id) DO NOTHING
    """,
        (
            schedule_id,
            version,
            target["location_id"],
            target["week_start"],
            now,
            sorted({row["employee_id"] for row in baseline + current_snapshot}),
        ),
    )

def versions(conn, schedule_id: UUID, *, version: int | None = None, limit: int | None = None) -> list[dict]:
    target = _target(conn, schedule_id)
    with conn.cursor(row_factory=dict_row) as cursor:
        return execute_statement(
            cursor,
            """
            SELECT v.schedule_id, v.version, v.published_at, v.published_by, v.snapshot, v.diff
            FROM schedule_versions v JOIN schedules s USING (tenant_id, schedule_id)
            WHERE v.tenant_id = app_current_tenant() AND s.location_id = %s AND s.week_start = %s
              AND (%s::integer IS NULL OR v.version = %s)
            ORDER BY v.version DESC, v.published_at DESC, v.schedule_id DESC
            LIMIT %s
        """,
            (target["location_id"], target["week_start"], version, version, limit),
        ).fetchall()
