"""CS-021h — trusted runtime protected-leave producer and guarded self-cover boundary.

The call-out / coverage workflow must never require an employee to arrange their own replacement
for covered NYC ESSTA protected leave (safe, sick or prenatal). This module is the *trusted
producer* that F19.ac7 defers to: it derives the protected classification from a tenant-scoped
canonical authority — never from attacker-controllable request input — and assembles the engine's
cause-free ``protected_leave`` / ``requires_employee_to_find_cover`` facts before the guarded
action runs. The decision itself stays in ``compliance.engine`` (the ``NYC-ESSTA-NO-REPLACE``
process rule); this module supplies the fact and enforces the verdict at the action boundary.

Source status. The production classification source is not yet approved, so the canonical rule
stays ``VERIFY``. The reader resolves facts from the tenant-scoped relation ``protected_leave_facts``;
until the approved source populates that relation and the rule is verified, every attempt to impose
employee self-cover is refused. A restricted synthetic fixture proves protected / ordinary / unknown behavior
(``test_cs021h_protected_leave_db.py``). No request and no app role can write an authoritative fact.

Privacy. The reader never reads or returns the sensitive leave cause (the relation is cause-free by
construction); only the classification and a system-level source/version lineage are carried, and
neither the refusal nor the allow response exposes the classification. The refusal is a single
stable minimal response, identical whether the leave is protected or merely unknown, so it cannot be
used to infer that an employee is on protected (e.g. medical) leave.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg

from compliance.engine import (
    ComplianceConfigError,
    ComplianceUnavailable,
    Employee,
    Proposal,
    Rule,
    Snapshot,
    evaluate,
)
from data_access.session import execute_statement

# The canonical NYC ESSTA no-replacement rule id, the tenant-scoped authority relation, and the
# restricted accessor function through which the integration reads it (migration 0052). App roles
# have no direct SELECT on the relation; only the accessor (EXECUTE-limited to app_rw) exposes rows.
ESSTA_RULE_ID = "NYC-ESSTA-NO-REPLACE"
_CANONICAL_RELATION = "protected_leave_facts"
_CANONICAL_ACCESSOR = "read_protected_leave_facts"


class LeaveFactsUnavailable(Exception):
    """The canonical protected-leave authority is absent or temporarily inaccessible.

    Treated as fail-closed by the boundary: an unreadable source never opens mandatory self-cover.
    """


class SelfCoverForbidden(Exception):
    """Requiring this employee to arrange their own coverage is refused (fail-closed).

    The message, code and alternatives are a stable minimal response: they are identical whether the
    leave is protected or its classification is unknown, and they carry no leave cause, no protected
    classification and no record lineage.
    """

    # One stable, cause-free message for every fail-closed outcome.
    _CODE = "self_cover_not_permitted"
    _MESSAGE = "This change cannot require the employee to arrange their own coverage."
    _ALTERNATIVES = ("manager_led_coverage_search", "optional_voluntary_coverage")

    def __init__(self) -> None:
        self.status = 409
        self.code = self._CODE
        self.message = self._MESSAGE
        self.alternatives = list(self._ALTERNATIVES)
        super().__init__(self._MESSAGE)


@dataclass(frozen=True)
class LeaveClassification:
    """A cause-free classification of one employee's leave over a requested interval.

    ``status`` is ``protected`` / ``ordinary`` / ``unknown``. ``source`` / ``source_version`` are the
    authoritative record's auditable lineage (system identifiers, never the sensitive cause).
    """

    status: str
    effective_start: datetime | None = None
    effective_end: datetime | None = None
    source: str | None = None
    source_version: str | None = None


_VALID_STATUS = frozenset({"protected", "ordinary", "unknown"})
# Only these roles may read the authoritative facts (narrow read privilege; employees cannot).
_READ_ROLES = ("app_rw",)


def _utc(value: datetime) -> datetime:
    """Normalize an aware instant to UTC.

    Required before any ordering or interval math: two aware datetimes that share one ``tzinfo``
    object are compared by CPython on their naive wall-clock fields, which ignores ``fold`` and so
    mis-orders a fall-back DST interval (e.g. 01:45 fold=0 -> 01:15 fold=1, a real +30 min span, is
    otherwise seen as reversed). Converting to UTC makes every comparison an absolute-time comparison.
    """
    return value.astimezone(UTC)


def _overlaps(start: datetime, end: datetime, lo: datetime, hi: datetime) -> bool:
    # Half-open intervals: [lo, hi) overlaps [start, end) iff lo < end and hi > start. A fact that
    # merely touches the boundary (hi == start) does not overlap. All operands must be UTC.
    return lo < end and hi > start


def _fully_covered(ranges: list[tuple[datetime, datetime]], start: datetime, end: datetime) -> bool:
    """True iff the union of ``ranges`` covers [start, end) with no gap."""
    cursor = start
    for lo, hi in sorted(ranges):
        if lo > cursor:  # a gap before this range
            return False
        cursor = max(cursor, hi)
        if cursor >= end:
            return True
    return cursor >= end


def _resolve(rows, interval_start: datetime, interval_end: datetime) -> LeaveClassification:
    """Resolve authoritative rows to a classification; anything ambiguous fails closed to unknown.

    ``rows`` are ``(classification, effective_start, effective_end, source, source_version)``. The
    resolution is protective: any protected fact overlapping the interval classifies it protected;
    an ordinary classification requires the ordinary facts to *fully* cover the interval AND no
    conflicting fact; an explicit ``unknown`` fact, a protected/ordinary conflict, partial coverage
    and an empty result all resolve to ``unknown`` (fail closed). Every instant is normalized to UTC
    first so a fall-back DST interval is ordered by absolute time, not wall clock.
    """
    start, end = _utc(interval_start), _utc(interval_end)

    def overlapping(kind):
        return [r for r in rows if r[0] == kind and _overlaps(start, end, _utc(r[1]), _utc(r[2]))]

    protected = overlapping("protected")
    ordinary = overlapping("ordinary")
    # An explicitly recorded "unknown" authoritative fact asserts the classification is not settled;
    # it must never be absorbed into an "ordinary" conclusion.
    unsettled = overlapping("unknown")
    if protected and not ordinary and not unsettled:
        row = protected[0]
        return LeaveClassification("protected", _utc(row[1]), _utc(row[2]), row[3], row[4])
    if protected or unsettled:  # a conflict or an explicit unknown fails closed
        return LeaveClassification("unknown")
    if ordinary and _fully_covered([(_utc(r[1]), _utc(r[2])) for r in ordinary], start, end):
        row = ordinary[0]
        return LeaveClassification("ordinary", _utc(row[1]), _utc(row[2]), row[3], row[4])
    return LeaveClassification("unknown")


def classify_leave(conn, employee_id: int, interval_start: datetime, interval_end: datetime) -> LeaveClassification:
    """Resolve the scoped employee's protected-leave classification over [start, end).

    Reads only the tenant-scoped canonical authority under the caller's RLS context. The free-text
    time-off reason, the ordinary time-off type and a workflow approval are deliberately NOT consulted
    — they are insufficient to establish protection. An absent or inaccessible source raises
    :class:`LeaveFactsUnavailable` (fail closed), never a silent "ordinary".
    """
    if type(employee_id) is not int or not -(2**31) <= employee_id < 2**31:
        raise ValueError("employee_id must be an int in PostgreSQL integer range")
    for value, label in ((interval_start, "interval_start"), (interval_end, "interval_end")):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{label} must be a timezone-aware datetime")
    # Normalize to UTC before validation and interval math so a fall-back DST span is ordered by
    # absolute time (not wall clock), then compare and query in UTC.
    start, end = _utc(interval_start), _utc(interval_end)
    if end <= start:
        raise ValueError("interval_end must be after interval_start")
    _require_scoped_read(conn)
    try:
        # A savepoint so an absent/failed source does not poison the caller's surrounding transaction.
        with conn.transaction():
            rows = execute_statement(
                conn,
                f"""
                SELECT classification, effective_start, effective_end, source, source_version
                FROM public.{_CANONICAL_ACCESSOR}(%s, %s, %s)
                """,
                (employee_id, start, end),
            ).fetchall()
    except psycopg.Error as exc:
        # UndefinedFunction (accessor not yet provisioned) or any access failure is fail-closed input.
        raise LeaveFactsUnavailable("protected-leave authority is unavailable") from exc
    return _resolve(rows, start, end)


def _require_scoped_read(conn) -> str:
    """Refuse to read authoritative facts outside a tenant-scoped reader transaction.

    RLS only isolates tenants when a scoped role and ``app.tenant_id`` are set inside an explicit
    transaction; an autocommit, unscoped or wrong-role session could read the wrong rows, so the read
    fails closed instead.
    """
    if getattr(conn, "autocommit", False) or getattr(getattr(conn, "info", None), "transaction_status", None) != 2:
        raise LeaveFactsUnavailable("protected-leave read requires an active scoped transaction")
    role, tenant = execute_statement(
        conn, "SELECT current_user, current_setting('app.tenant_id', true)"
    ).fetchone()
    if role not in _READ_ROLES or not tenant:
        raise LeaveFactsUnavailable("protected-leave read requires a tenant-scoped app_rw session")
    return tenant


def _essta_snapshot(conn, proposal: Proposal) -> Snapshot:
    """Build a focused snapshot carrying only the canonical NYC-ESSTA-NO-REPLACE rule.

    Scoping the snapshot to the one rule keeps the self-cover verdict keyed to the no-replacement
    protection and decoupled from unrelated schedule rules. ``is_enrolled`` is forced False because
    the process rule is enrollment-independent, so the ESSTA check never needs school-calendar data.
    If the canonical rule is absent the snapshot has no rules and the engine refuses to decide, which
    the boundary treats as fail closed.
    """
    tenant = execute_statement(
        conn, "SELECT timezone, jurisdiction FROM tenants WHERE id = %s", (proposal.tenant_id,)
    ).fetchone()
    if tenant is None or not tenant[0]:
        raise ComplianceUnavailable("tenant timezone not visible")
    emp = execute_statement(
        conn, "SELECT dob FROM employees WHERE employee_id = %s", (proposal.employee_id,)
    ).fetchone()
    if emp is None or emp[0] is None:
        raise ComplianceUnavailable("employee dob not visible")
    try:
        zone = ZoneInfo(tenant[0])
        first_day = proposal.start_at.astimezone(zone).date()
        last_day = (proposal.end_at - timedelta(microseconds=1)).astimezone(zone).date()
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ComplianceUnavailable("tenant timezone not visible") from None
    rows = execute_statement(
        conn,
        """
        SELECT rule_id, jurisdiction, enforcement, applies_age_min, applies_age_max,
               applies_school_status, applies_day_type, applies_season, requires_employer_flag,
               metric, operator, value_num, value_text, unit, consequence, waivable_by_consent,
               waiver_doc_required, priority, effective_from, effective_to, verification_status,
               verified_on, source_citation, source_url
        FROM labor_rules
        WHERE rule_id = %s AND deleted_at IS NULL
          AND effective_from <= %s AND (effective_to IS NULL OR effective_to > %s)
        """,
        (ESSTA_RULE_ID, last_day, first_day),
    ).fetchall()
    if len(rows) != 1:
        raise ComplianceUnavailable("one applicable leave rule is required")
    row = rows[0]
    rule = _rule_from_row(row)
    try:
        source = urlsplit(row[23] or "")
        approved_url = source.scheme in ("http", "https") and bool(source.hostname)
    except ValueError:
        approved_url = False
    if (rule.verification_status != "VERIFIED" or rule.effective_from > first_day
            or (rule.effective_to is not None and rule.effective_to <= last_day)
            or row[21] is None or not (row[22] or "").strip() or not approved_url):
        raise ComplianceUnavailable("approved leave rule evidence is unavailable")
    rules = (rule,)
    jurisdictions = tuple(part for part in str(tenant[1]).split("+") if part)
    return Snapshot(
        tenant_id=str(proposal.tenant_id), timezone=tenant[0], jurisdictions=jurisdictions,
        employer_flags={}, employee=Employee(proposal.employee_id, emp[0], Decimal("0"), False, None, False),
        rules=rules, waivers=(), days={}, labor_days={}, wage_floor=None,
    )


def _rule_from_row(row) -> Rule:
    return Rule(
        rule_id=row[0], jurisdiction=row[1], enforcement=row[2],
        applies_age_min=row[3], applies_age_max=row[4], applies_school_status=row[5],
        applies_day_type=row[6], applies_season=row[7], requires_employer_flag=row[8],
        metric=row[9], operator=row[10], value_num=None if row[11] is None else Decimal(row[11]),
        value_text=row[12], unit=row[13], consequence=row[14],
        waivable_by_consent=bool(row[15]), waiver_doc_required=bool(row[16]),
        priority=row[17] or 0, effective_from=row[18], effective_to=row[19],
        verification_status=row[20] or "",
    )


def guard_self_cover(
    conn,
    *,
    tenant_id,
    location_id: int,
    employee_id: int,
    role: str,
    shift_start: datetime,
    shift_end: datetime,
    requires_self_cover: bool,
    classifier=classify_leave,
    snapshot_loader=None,
) -> dict:
    """Enforce the no-replacement protection at the real self-cover action boundary.

    ``requires_self_cover`` is the *server action's* semantics (set by the code path, never by the
    requester): True for an action that would make the employee find their own replacement, False for
    optional or manager-led coverage. When False the action is always permitted and the sensitive
    source is never read — optional and supervisor-led coverage are preserved.

    When True the classification is read from the canonical authority inside the caller's
    transaction, assembled onto a cause-free :class:`~compliance.engine.Proposal`, and the engine's
    ``NYC-ESSTA-NO-REPLACE`` verdict decides: protected FAILs, unknown / contradictory facts and an
    unavailable source raise, and all of these fail closed to :class:`SelfCoverForbidden`. Reading
    inside the caller's transaction means a retry re-reads a reclassified fact. There is deliberately
    no parameter by which a caller can supply the protected fact itself.
    """
    if not isinstance(requires_self_cover, bool):
        raise ValueError("requires_self_cover must be a real bool")
    for value, label in ((shift_start, "shift_start"), (shift_end, "shift_end")):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{label} must be a timezone-aware datetime")
    # Normalize to UTC up front so both the fact read and the engine span validation order the shift
    # by absolute time (a fall-back DST span would otherwise read as reversed).
    shift_start, shift_end = _utc(shift_start), _utc(shift_end)
    if not requires_self_cover:
        # Optional / manager-led coverage: never blocked, and the sensitive source is not touched.
        return {"allowed": True, "basis": "coverage_not_mandatory"}

    try:
        if classifier is classify_leave and _require_scoped_read(conn) != str(tenant_id):
            raise LeaveFactsUnavailable("tenant database scope mismatch")
        classification = classifier(conn, employee_id, shift_start, shift_end)
    except LeaveFactsUnavailable:
        raise SelfCoverForbidden() from None
    if classification.status not in _VALID_STATUS:
        raise SelfCoverForbidden() from None
    # unknown -> None lets the engine fail closed (it refuses to skip the protection); protected ->
    # True, ordinary -> False. The cause is never part of this mapping.
    protected_leave = {"protected": True, "ordinary": False, "unknown": None}[classification.status]

    proposal = Proposal(
        tenant_id=str(tenant_id), location_id=location_id, employee_id=employee_id, role=role,
        start_at=shift_start, end_at=shift_end, breaks=[],
        requires_employee_to_find_cover=True, protected_leave=protected_leave,
    )
    load = snapshot_loader or _essta_snapshot
    try:
        evaluation = evaluate(proposal, snapshot=load(conn, proposal))
    except (ComplianceUnavailable, ComplianceConfigError):
        # Unknown or contradictory applicability, or no canonical rule: refuse to skip the protection.
        raise SelfCoverForbidden() from None

    verdict = next((r for r in evaluation.results if r.rule_id == ESSTA_RULE_ID), None)
    if verdict is None or verdict.result != "PASS":
        # No applicable no-replacement verdict means we cannot confirm the change is lawful -> deny.
        raise SelfCoverForbidden()
    return {"allowed": True, "basis": "coverage_permitted"}
