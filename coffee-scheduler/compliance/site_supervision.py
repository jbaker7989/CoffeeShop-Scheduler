"""Resolve planned, store-scoped certified supervision from reviewed evidence."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg.types.multirange import Multirange
from psycopg.types.range import Range
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from data_access.session import execute_statement

from .supervision import LEGACY_COVERAGE_RULE as LEGACY_COVERAGE_RULE
from .supervision import METRIC as METRIC
from .supervision import RULE_ID as RULE_ID
from .supervision import Interval, Supervision, SupervisorPresence, supervision_rule_minimum


@dataclass(frozen=True, slots=True)
class Requirement:
    location_id: int
    day: date
    minimum: int
    operating: tuple[Interval, ...]
    duty: tuple[SupervisorPresence, ...]


class EvidenceUnavailable(ValueError):
    def __init__(self, day: date):
        self.day = day
        super().__init__(f"{RULE_ID}: reviewed supervision evidence is incomplete for {day}.")


class ReviewedInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: AwareDatetime
    end: AwareDatetime


class ReviewedDuty(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
    credential_id: UUID
    intervals: Annotated[list[ReviewedInterval], Field(min_length=1, max_length=48)]


class ReviewedDay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    operating: Annotated[list[ReviewedInterval], Field(max_length=48)]
    duty: Annotated[list[ReviewedDuty], Field(max_length=100)]
    source_ref: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")]
    expected_revision: Annotated[int, Field(strict=True, ge=0, lt=2**31 - 1)]


def _day_bounds(day, zone):
    return Interval(datetime.combine(day, time(), zone), datetime.combine(day + timedelta(days=1), time(), zone))


def _reviewed_ranges(windows, bounds):
    ordered = sorted((Interval(item.start, item.end) for item in windows), key=lambda span: span.start)
    previous = bounds.start
    for span in ordered:
        if span.start < previous or span.end > bounds.end:
            raise ValueError("Reviewed windows overlap or exceed the local day.")
        previous = span.end
    return Multirange(Range(span.start, span.end, "[)") for span in ordered)


def record_reviewed_day(conn, location_id: int, evidence: ReviewedDay) -> int:
    """Replace a complete store day using a revision checked under the scheduling evidence lock."""
    if type(location_id) is not int or not 0 < location_id < 2**31:
        raise ValueError("A valid store ID is required.")
    execute_statement(conn, "SELECT public.lock_schedule_evidence(app_current_tenant())")
    scope = execute_statement(conn, """
        SELECT id, timezone FROM tenants WHERE id = app_current_tenant() AND status = 'active'
    """).fetchone()
    if scope is None:
        raise ValueError("An active tenant is required.")
    tenant_id, timezone = scope
    bounds = _day_bounds(evidence.day, ZoneInfo(timezone))
    operating = _reviewed_ranges(evidence.operating, bounds)
    if (not operating and evidence.duty
            or len({person.employee_id for person in evidence.duty}) != len(evidence.duty)):
        raise ValueError("Use one duty record per supervisor, on an operating day.")
    duty = sorted((person.employee_id, person.credential_id, _reviewed_ranges(person.intervals, bounds))
                  for person in evidence.duty)
    content = str((evidence.source_ref, str(operating),
                   tuple((employee, str(credential), str(ranges)) for employee, credential, ranges in duty)))
    digest = sha256(content.encode()).hexdigest()
    key = (tenant_id, location_id, evidence.day)
    previous = execute_statement(conn, """
        SELECT revision, source_digest FROM store_supervision_operating_days
        WHERE (tenant_id, location_id, local_day) = (%s, %s, %s)
    """, key).fetchone()
    revision, previous_digest = previous or (0, None)
    if previous_digest == digest and evidence.expected_revision in (revision, revision - 1):
        return revision
    if revision != evidence.expected_revision or revision >= 2**31 - 1:
        raise ValueError("The reviewed day changed. Use its current revision.")

    execute_statement(conn, """
        INSERT INTO store_supervision_operating_days
            (tenant_id, location_id, local_day, operating, source_ref, source_digest, revision)
        VALUES (%s,%s,%s,%s::tstzmultirange,%s,%s,%s)
        ON CONFLICT (tenant_id, location_id, local_day) DO UPDATE SET
            operating = EXCLUDED.operating, source_ref = EXCLUDED.source_ref,
            source_digest = EXCLUDED.source_digest, revision = EXCLUDED.revision
    """, (*key, operating, evidence.source_ref, digest, revision + 1))
    # A correction retires the previous duty without deleting its identity.
    execute_statement(conn, """
        UPDATE store_supervision_duty SET on_duty = '{}'::tstzmultirange
        WHERE (tenant_id, location_id, local_day) = (%s, %s, %s)
          AND employee_id <> ALL(%s::integer[]) AND on_duty <> '{}'::tstzmultirange
    """, (*key, [employee for employee, _credential, _ranges in duty]))
    for employee, credential, ranges in duty:
        execute_statement(conn, """
            INSERT INTO store_supervision_duty
                (tenant_id, location_id, local_day, employee_id, credential_id, on_duty, source_ref)
            VALUES (%s,%s,%s,%s,%s,%s::tstzmultirange,%s)
            ON CONFLICT (tenant_id, location_id, local_day, employee_id) DO UPDATE SET
                credential_id = EXCLUDED.credential_id, on_duty = EXCLUDED.on_duty, source_ref = EXCLUDED.source_ref
        """, (*key, employee, credential, ranges, evidence.source_ref))
    return revision + 1


def _spans(ranges, day):
    spans = []
    for interval in ranges:
        if interval.lower is None or interval.upper is None or interval.bounds != "[)":
            raise ValueError("Invalid bounded operating or duty interval")
        span = Interval(interval.lower, interval.upper)
        if span.start < day.start or span.end > day.end:
            raise ValueError("Operating and duty intervals must fit the local day")
        spans.append(span)
    return tuple(spans)


def _duty(conn, location_id, day, bounds):
    candidates = execute_statement(conn, """
        SELECT d.employee_id, d.on_duty
        FROM store_supervision_duty d
        JOIN employees e USING (tenant_id, employee_id)
        JOIN employee_credentials c ON (c.tenant_id, c.employee_id, c.id) =
                                        (d.tenant_id, d.employee_id, d.credential_id)
        WHERE d.tenant_id = app_current_tenant() AND d.location_id = %s AND d.local_day = %s
          AND e.deleted_at IS NULL AND c.credential_type = 'food_protection'
          AND c.valid_from > DATE '0001-01-01' AND length(trim(c.document_reference)) > 0
          AND c.valid_from <= %s AND (c.valid_to IS NULL OR c.valid_to > %s)
          AND NOT EXISTS (
              SELECT 1 FROM time_off_requests t
              WHERE t.tenant_id = d.tenant_id AND t.employee_id = d.employee_id AND t.status = 'approved'
                AND %s BETWEEN t.start_date AND t.end_date
          )
          AND NOT EXISTS (
              SELECT 1 FROM store_supervision_duty peer
              WHERE peer.tenant_id = d.tenant_id AND peer.employee_id = d.employee_id
                AND peer.local_day = d.local_day AND peer.location_id <> d.location_id
                AND peer.on_duty && d.on_duty
          )
          AND NOT EXISTS (
              SELECT 1 FROM shift_assignments a
              JOIN shifts sh USING (tenant_id, shift_id)
              JOIN schedules s USING (tenant_id, schedule_id)
              WHERE a.tenant_id = d.tenant_id AND a.employee_id = d.employee_id AND sh.location_id <> d.location_id
                AND a.deleted_at IS NULL AND sh.deleted_at IS NULL AND s.deleted_at IS NULL AND s.status = 'published'
                AND CASE WHEN sh.start_at IS NULL OR sh.end_at IS NULL OR sh.start_at >= sh.end_at
                    THEN true ELSE d.on_duty && tstzrange(sh.start_at, sh.end_at, '[)') END
          )
    """, (location_id, day, day, day, day)).fetchall()
    return tuple(SupervisorPresence(employee_id, piece) for employee_id, on_duty in candidates
                 for piece in _spans(on_duty, bounds))


def active_rules(conn, first_day, end_day):
    rows = execute_statement(conn, """
        SELECT r.effective_from, r.effective_to, r.verification_status, r.metric,
               r.operator, r.unit, r.enforcement, r.value_num
        FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
        WHERE r.tenant_id = app_current_tenant() AND r.rule_id = %s AND r.metric = %s
          AND r.jurisdiction = ANY(string_to_array(t.jurisdiction, '+'))
          AND r.effective_from < %s AND (r.effective_to IS NULL OR r.effective_to > %s)
          AND r.deleted_at IS NULL
    """, (RULE_ID, METRIC, end_day, first_day)).fetchall()
    return [(start, end, supervision_rule_minimum(metric, operator, unit, enforcement, minimum), status)
            for start, end, status, metric, operator, unit, enforcement, minimum in rows]


def active_requirements(rules, day):
    return [(minimum, status) for start, end, minimum, status in rules
            if start <= day and (end is None or day < end)]


def reviewed_days(conn, location_id, first_day, end_day, zone, rules):
    """Yield complete planned requirements at store/date granularity."""
    if not rules:
        return
    by_day = dict(execute_statement(conn, """
        SELECT local_day, operating FROM store_supervision_operating_days
        WHERE tenant_id = app_current_tenant() AND location_id = %s
          AND local_day >= %s AND local_day < %s
    """, (location_id, first_day, end_day)).fetchall())
    for offset in range((end_day - first_day).days):
        day = first_day + timedelta(days=offset)
        active = active_requirements(rules, day)
        if not active:
            continue
        try:
            if len(active) != 1 or day not in by_day:
                raise ValueError
            minimum, status = active[0]
            if status != "VERIFIED" or minimum is None or not minimum.is_finite() or (
                minimum <= 0 or minimum != minimum.to_integral_value()
            ):
                raise ValueError
            bounds = _day_bounds(day, zone)
            operating = _spans(by_day[day], bounds)
            duty = _duty(conn, location_id, day, bounds) if operating else ()
        except (ValueError, TypeError, OverflowError):
            yield EvidenceUnavailable(day)
            continue
        yield bounds, Requirement(location_id, day, int(minimum), operating, duty)


def _roster_presences(duty, rows, location_id):
    """Intersect each reviewed on-duty interval with the supervisor's actual same-store roster spans.

    Reviewed duty records who was *designated* to supervise; it is not presence on its own. A
    supervisor only counts for a given schedule where an actual same-store assignment overlaps their
    reviewed on-duty time, so a designated-but-unassigned (or foreign-store, or only partially
    assigned) supervisor contributes no coverage. Shared by publication preflight and per-shift
    explanation so both judge the same roster identically.
    """
    presences = []
    for witness in duty:
        for row in rows:
            if row["employee_id"] != witness.employee_id or row["location_id"] != location_id:
                continue
            starts_at, ends_at = row["start_at"], row["end_at"]
            if (starts_at is None or ends_at is None
                    or starts_at.utcoffset() is None or ends_at.utcoffset() is None):
                continue
            start = max(starts_at.astimezone(UTC), witness.interval.start)
            end = min(ends_at.astimezone(UTC), witness.interval.end)
            if start < end:
                presences.append(SupervisorPresence(witness.employee_id, Interval(start, end)))
    return tuple(presences)


def planned_supervision(conn, tenant_id, location_id, day, zone, rows):
    """Build the reviewed planned ``Supervision`` for one store-day under the active session tenant.

    ``rows`` are the actual roster assignment spans of the schedule being evaluated (mappings with
    ``employee_id``, ``location_id``, ``start_at`` and ``end_at``). Reviewed on-duty time is counted
    as presence only where it overlaps a same-store assignment for that supervisor, matching the
    publication preflight so an explanation never claims continuous coverage for a roster that
    publication would refuse. Returns ``None`` when the verified rule is inactive for the day or the
    reviewed evidence is incomplete, so per-shift callers keep the documented fail-closed behavior
    for missing evidence instead of silently treating an unsupervised day as covered.
    """
    end_day = day + timedelta(days=1)
    rules = active_rules(conn, day, end_day)
    if not rules:
        return None
    for item in reviewed_days(conn, location_id, day, end_day, zone, rules):
        if isinstance(item, EvidenceUnavailable):
            return None
        bounds, requirement = item
        presence = _roster_presences(requirement.duty, rows, location_id)
        return Supervision(str(tenant_id), location_id, bounds, requirement.operating, presence)
    return None


def issues_for_week(conn, tenant_id, location_id, week_start, zone, rows):
    """Validate the whole site's planned operating time, even with no assignments."""
    end_day = week_start + timedelta(days=7)
    rules = active_rules(conn, week_start, end_day)
    issues = []
    for item in reviewed_days(conn, location_id, week_start, end_day, zone, rules):
        if isinstance(item, EvidenceUnavailable):
            issues.append({"group": "supervision_incomplete", "rule_id": RULE_ID, "day": item.day.isoformat(),
                           "reason": "Reviewed supervision evidence is incomplete."})
            continue
        bounds, requirement = item
        presences = _roster_presences(requirement.duty, rows, location_id)
        evidence = Supervision(tenant_id, location_id, bounds, requirement.operating, presences)
        gap = evidence.first_gap(requirement.minimum)
        if gap is not None:
            issues.append({"group": "supervision_gap", "rule_id": RULE_ID,
                           "start_at": gap.start.isoformat(), "end_at": gap.end.isoformat(),
                           "reason": "The operating interval has no eligible planned supervision."})
    return issues
