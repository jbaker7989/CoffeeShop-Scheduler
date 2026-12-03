"""Record and assess attested supervision for completed store days."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from data_access.session import execute_statement
from data_access.soft_delete import show_deleted_for_operation

from .site_supervision import (
    RULE_ID,
    ReviewedDay,
    ReviewedDuty,
    _day_bounds,
    _reviewed_ranges,
    _spans,
    active_rules,
)
from .supervision import Interval, Supervision, SupervisorPresence

_DUTY = TypeAdapter(list[ReviewedDuty])


@dataclass(frozen=True, slots=True)
class ActualAssessment:
    status: Literal["covered", "gap", "unavailable"]
    revision: int | None = None
    gap: Interval | None = None
    reason: str | None = None
    evidence: dict | None = None

    def to_dict(self) -> dict:
        return {
            "rule_id": RULE_ID, "kind": "actual", "status": self.status, "revision": self.revision,
            "reason": self.reason, "evidence": self.evidence,
            "gap": None if self.gap is None else {
                "start": self.gap.start.isoformat(), "end": self.gap.end.isoformat(),
            },
        }


def _scope(conn):
    return execute_statement(conn, """
        SELECT id, timezone, clock_timestamp() FROM tenants
        WHERE id = app_current_tenant() AND status IN ('active','trial')
    """).fetchone()


def record_day(conn, location_id: int, record: ReviewedDay) -> int:
    if type(location_id) is not int or not 0 < location_id < 2**31:
        raise ValueError("A valid store ID is required.")
    execute_statement(conn, "SELECT public.lock_schedule_evidence(app_current_tenant())")
    scope = _scope(conn)
    if scope is None:
        raise ValueError("An active tenant is required.")
    tenant, zone_name, now = scope
    bounds = _day_bounds(record.day, ZoneInfo(zone_name))
    if bounds.end > now:
        raise ValueError("Actual observations require a completed store day.")
    operating = _reviewed_ranges(record.operating, bounds)
    if len({duty.employee_id for duty in record.duty}) != len(record.duty) or (not operating and record.duty):
        raise ValueError("Use one observation per supervisor, on an operating day.")
    observations = []
    for duty in sorted(record.duty, key=lambda item: item.employee_id):
        if execute_statement(conn, """
            SELECT 1 FROM employee_credentials
            WHERE tenant_id = app_current_tenant() AND employee_id=%s AND id=%s
        """, (duty.employee_id, duty.credential_id)).fetchone() is None:
            raise ValueError("An observation's credential is unavailable in this scope.")
        intervals = _reviewed_ranges(duty.intervals, bounds)
        observations.append({
            "employee_id": duty.employee_id, "credential_id": str(duty.credential_id),
            "intervals": [{"start": span.lower.isoformat(), "end": span.upper.isoformat()} for span in intervals],
        })
    content = json.dumps((record.source_ref, str(operating), observations), sort_keys=True)
    digest = sha256(content.encode()).hexdigest()
    key = (tenant, location_id, record.day)
    latest = execute_statement(conn, """
        SELECT revision, source_digest FROM store_actual_supervision_reviews
        WHERE (tenant_id,location_id,local_day)=(%s,%s,%s) ORDER BY revision DESC LIMIT 1
    """, key).fetchone()
    revision, prior = latest or (0, None)
    if prior == digest and record.expected_revision in (revision, revision - 1):
        return revision
    if revision != record.expected_revision or revision >= 2**31 - 1:
        raise ValueError("The actual review changed. Use its current revision.")
    execute_statement(conn, """
        INSERT INTO store_actual_supervision_reviews
          (tenant_id,location_id,local_day,revision,operating,observed,source_ref,source_digest)
        VALUES (%s,%s,%s,%s,%s::tstzmultirange,%s,%s,%s)
    """, (*key, revision + 1, operating, Jsonb(observations), record.source_ref, digest))
    return revision + 1


def assess_day(conn, location_id: int, day: date) -> ActualAssessment:
    """Assess what was observed without consulting planned schedules or attendance guesses."""
    try:
        scope = _scope(conn)
        if scope is None:
            return ActualAssessment("unavailable", reason="scope_unavailable")
        tenant, zone_name, now = scope
        bounds = _day_bounds(day, ZoneInfo(zone_name))
        if bounds.end > now:
            return ActualAssessment("unavailable", reason="day_incomplete")
        rules = active_rules(conn, day, day + timedelta(days=1))
        if len(rules) != 1:
            return ActualAssessment("unavailable", reason="rule_unavailable")
        effective_from, effective_to, minimum, status = rules[0]
        if (status != "VERIFIED" or minimum is None or not minimum.is_finite()
                or minimum <= 0 or minimum != minimum.to_integral_value()):
            return ActualAssessment("unavailable", reason="rule_unavailable")
        reviews = execute_statement(conn, """
            SELECT DISTINCT ON (location_id) location_id, revision, operating, observed, source_digest
            FROM store_actual_supervision_reviews
            WHERE tenant_id = app_current_tenant() AND local_day=%s
            ORDER BY location_id,revision DESC
        """, (day,)).fetchall()
        target = next((row for row in reviews if row[0] == location_id), None)
        if target is None:
            return ActualAssessment("unavailable", reason="review_missing")
        _, revision, operating, observed, digest = target
        details = {
            "location_id": location_id, "local_day": day.isoformat(), "timezone": zone_name,
            "evaluated_at": now.isoformat(), "source_digest": digest,
            "rule_version": {"from": effective_from.isoformat(), "to": effective_to.isoformat() if effective_to else None,
                             "minimum": int(minimum)},
        }
        claimed = _observed_spans(observed, bounds)
        by_employee = defaultdict(list)
        for witness, _ in claimed:
            by_employee[witness.employee_id].append(witness.interval)
        conflicts = []
        for store, peer_revision, _, peer, _ in reviews:
            if store == location_id or not by_employee:
                continue
            if any(piece.interval.start < ours.end and ours.start < piece.interval.end
                   for piece, _ in _observed_spans(peer, bounds) for ours in by_employee.get(piece.employee_id, ())):
                conflicts.append({"location_id": store, "revision": peer_revision})
        if conflicts:
            return ActualAssessment("unavailable", revision, reason="conflicting_observations",
                                    evidence={**details, "conflicting_stores": conflicts})
        with show_deleted_for_operation(conn):
            eligible = {
                (employee_id, credential_id): archived_at
                for employee_id, credential_id, archived_at in execute_statement(conn, """
                    SELECT c.employee_id, c.id, e.deleted_at FROM employee_credentials c
                    JOIN employees e USING (tenant_id,employee_id)
                    WHERE c.tenant_id = app_current_tenant()
                      AND c.credential_type='food_protection' AND length(trim(c.document_reference)) > 0
                      AND c.valid_from > DATE '0001-01-01' AND c.valid_from <= %s
                      AND (c.valid_to IS NULL OR %s < c.valid_to)
                      AND c.employee_id = ANY(%s::integer[])
                """, (day, day, list(by_employee))).fetchall()
            }
        presences = []
        for piece, credential in claimed:
            key = piece.employee_id, credential
            if key not in eligible:
                continue
            start, end = piece.interval.start, piece.interval.end
            archived_at = eligible[key]
            if archived_at is not None:
                end = min(end, archived_at)
            if start < end:
                presences.append(SupervisorPresence(piece.employee_id, Interval(start, end)))
        evidence = Supervision(str(tenant), location_id, bounds, _spans(operating, bounds), tuple(presences))
        coverage = tuple(evidence.coverage_segments())
        gap = next((segment for segment, count in coverage if count < minimum), None)
        details["coverage"] = [{"start": span.start.isoformat(), "end": span.end.isoformat(), "supervisors": count}
                               for span, count in coverage]
        return ActualAssessment("gap" if gap else "covered", revision, gap, evidence=details)
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
        return ActualAssessment("unavailable", reason="malformed_evidence")


def _observed_spans(observed, bounds):
    witnesses = _DUTY.validate_python(observed)
    if len({item.employee_id for item in witnesses}) != len(witnesses):
        raise ValueError("More than one observation for the same supervisor.")
    return [
        (SupervisorPresence(duty.employee_id, span), duty.credential_id)
        for duty in witnesses
        for span in _spans(_reviewed_ranges(duty.intervals, bounds), bounds)
    ]
