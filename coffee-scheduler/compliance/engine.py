"""CS-013 / F10 labor-compliance engine.

The solver and the LLM call this. They do not compute legality themselves.
Unknown metrics, a missing tenant, and an incomplete proposal raise — they never
all-pass. US-FED rules always apply: the tenant jurisdiction string does not
list them, and dropping them would make minor-occupation rules invisible.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from .supervision import Supervision

AGENT = "labor-compliance-agent"
FEDERAL = "US-FED"
RESULTS = frozenset({"PASS", "FAIL", "PREMIUM", "WARN"})
BLOCKING_ENFORCEMENT = frozenset({"HARD", "PROCESS"})
# Mirrors the `employees.role` CHECK constraint, so a role_eligibility rule listing anything else
# is a misconfiguration rather than a verdict.
ROLE_VOCABULARY = frozenset({"Barista", "Register", "Shift lead"})
# (metric, operator or "", unit or "") present in the committed Labor_Rules sheet.
SUPPORTED = frozenset({
    ("role_eligibility", "", "ROLE"),
    ("work_window", "BETWEEN", "TIME"),
    ("hours_paid_min", ">=", "HOURS"),
    ("process", "", "PROCESS"),
    ("certified_staff_on_site", ">=", "HEADCOUNT"),
    ("premium_amount", "", "USD"),
    ("rest_hours_between_shifts", ">=", "HOURS"),
    ("advance_notice_days", ">=", "DAYS"),
    ("rate", ">=", "USD"),
    ("rate", "", ""),
    ("break_minutes", ">=", "MINUTES"),
    ("hours_per_week", "<=", "HOURS"),
    ("hours_per_day", "<=", "HOURS"),
    ("days_per_week", "<=", "DAYS"),
    ("hours_per_week", "TRIGGER_WHEN_GT", "MULTIPLIER"),
    ("span_hours", "TRIGGER_WHEN_GT", "HOURS"),
})
ROLES = frozenset({"Barista", "Register", "Shift lead"})
WEEKLY_METRICS = frozenset({
    "hours_per_week", "hours_per_day", "days_per_week", "span_hours", "rest_hours_between_shifts",
})
# Specific statutory rules a generic consent waiver may NEVER suppress, so the protection is invariant
# to a stale `waivable_by_consent=TRUE` field on an un-upgraded row. NYC Admin Code 20-1231 owes the
# clopening pay regardless of written consent, so consent cannot flip its rest-rule FAIL to a "waived"
# PASS. Scoped by rule_id, NOT by metric: a company rest-hours *policy* rule may still be consent-
# waivable, so only the statutory clopening rule is listed here.
# Future verified profiles must supply supervision evidence. The seeded workbook still uses the
# legacy crew-headcount metric, whose supported vocabulary is pinned independently.
SUPERVISION_VOCABULARY = ("supervising_certified_staff_on_site", ">=", "HEADCOUNT")
EVALUABLE_VOCABULARY = SUPPORTED | {SUPERVISION_VOCABULARY}
NON_WAIVABLE_BY_CONSENT_RULES = frozenset({"NYC-FWW-CLOPEN"})
LAW_ID = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")
FLAG = re.compile(r"^([A-Za-z_]+)=(TRUE|FALSE)$", re.I)
CLOCK = re.compile(r"(\d{1,2}:\d{2})")


class ComplianceError(Exception):
    pass


class ComplianceUnavailable(ComplianceError):
    pass


class ComplianceConfigError(ComplianceError):
    pass


class ShiftNotPersisted(ComplianceError):
    pass


class CoverageConflict(ComplianceError):
    pass


@dataclass(frozen=True)
class Break:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class ShiftSpan:
    start: datetime
    end: datetime
    shift_id: str | None = None


@dataclass(frozen=True)
class CrewMember:
    employee_id: int
    food_protection_cert: bool
    name: str = ""


@dataclass(frozen=True)
class DutyFact:
    """One source-bound duty or equipment operation of a station (CS-021c).

    `device_class` is the RESOLVED operating class of a machine (e.g. "automatic_coffee_machine"); a
    machine whose class is not established (an "espresso" machine with `device_class=None`) stays
    unknown and is never assumed permitted. Validity is half-open `[valid_from, valid_to)` against the
    shift's venue-local date. The scheduling request, role title and free text cannot assert authority:
    a fact is used only when its `(tenant_id, location_id, station_id)` matches the authenticated
    proposal, so a cross-tenant or cross-store row is ignored.
    """

    tenant_id: str
    location_id: int
    station_id: str
    duty_code: str
    device_class: str | None
    valid_from: date
    valid_to: date | None
    provenance: str
    archived: bool = False


@dataclass(frozen=True)
class StationDutyEvidence:
    """The duty set trusted for one station (CS-021c).

    `complete=True` asserts the FULL set of duties for the station is captured — only then can the
    evidence permit a job the role-title allow-list would block. An incomplete, expired, archived or
    conflicting record never broadens eligibility; the engine falls back to the conservative role
    allow-list. Synthetic fixtures only: no approved real-device classification exists, so the rule
    stays VERIFY (see docs/sdd-cs021c.md).
    """

    tenant_id: str
    location_id: int
    station_id: str
    duties: tuple[DutyFact, ...]
    complete: bool
    valid_from: date
    valid_to: date | None
    provenance: str
    archived: bool = False


@dataclass
class Proposal:
    tenant_id: str
    location_id: int
    employee_id: int
    role: str
    start_at: datetime
    end_at: datetime
    breaks: list[Break]
    week_start: date | None = None
    week_shifts: list[ShiftSpan] | None = None
    week_complete: bool = False
    crew: list[CrewMember] | None = None
    crew_complete: bool = False
    call_out_reason: str | None = None
    requires_employee_to_find_cover: bool = False
    sent_home: bool = False
    posted_on: date | None = None
    schedule_change: bool = False
    shift_id: str | None = None
    schedule_id: str | None = None
    employer_id: str | None = None
    # Typed protected-leave applicability from the owning call-out/leave workflow (NYC ESSTA covers
    # safe AND sick AND prenatal leave). True = this absence is protected leave; False = ordinary
    # (non-protected) change; None = unknown. Kept free of the sensitive cause on purpose — the engine
    # never needs, stores, or emits why the leave is protected, only that it is. Appended LAST so legacy
    # positional Proposal callers (e.g. labor_compliance/service.py) cannot shift into it.
    protected_leave: bool | None = None
    # CS-021c: the stable station identities the actual assignment covers, for duty/equipment
    # evaluation. None = not provided → the conservative role-title allow-list is used unchanged.
    # Appended LAST, after protected_leave, so positional callers cannot shift into it.
    assignment_stations: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Rule:
    rule_id: str
    jurisdiction: str
    enforcement: str
    applies_age_min: int | None
    applies_age_max: int | None
    applies_school_status: str | None
    applies_day_type: str | None
    applies_season: str | None
    requires_employer_flag: str | None
    metric: str
    operator: str | None
    value_num: Decimal | None
    value_text: str | None
    unit: str | None
    consequence: str | None
    waivable_by_consent: bool
    waiver_doc_required: bool
    priority: int
    effective_from: date
    effective_to: date | None
    verification_status: str


@dataclass(frozen=True)
class Waiver:
    waiver_id: str
    employee_id: int
    rule_id: str
    valid_from: date
    valid_to: date | None
    doc_reference: str | None


@dataclass(frozen=True)
class Employee:
    employee_id: int
    dob: date
    hourly_rate: Decimal
    is_enrolled: bool
    has_other_employer: bool | None
    food_protection_cert: bool


@dataclass(frozen=True)
class DayFacts:
    in_session: bool
    day_before_school_day: bool


@dataclass
class Snapshot:
    tenant_id: str
    timezone: str
    jurisdictions: tuple[str, ...]
    employer_flags: dict[str, bool]
    employee: Employee
    rules: tuple[Rule, ...]
    waivers: tuple[Waiver, ...]
    days: dict[date, DayFacts]
    labor_days: dict[int, date]
    wage_floor: Decimal | None
    # CS-021c: source-bound duty/equipment evidence for the tenant's stations. Defaults empty, so an
    # install with no provisioned producer keeps the conservative role-title path. Appended LAST.
    station_duties: tuple[StationDutyEvidence, ...] = ()
    # BUG-096: canonical ``station_id -> location_id`` map for the authenticated tenant, read from the
    # stations table. The occupation path binds duty evidence to this canonical store (never the
    # self-reported evidence/shift store) and fails closed on a cross-store or nonexistent assignment
    # station. Empty = no map loaded (pure-unit snapshots) ⇒ the canonical guard is inert. Appended LAST.
    station_location: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    result: str
    premium_cost_usd: Decimal | None
    reason: str
    verification_status: str
    waived_by: str | None
    metric: str
    priority: int
    enforcement: str
    bound: Decimal | None = None


@dataclass(frozen=True)
class Evaluation:
    results: tuple[RuleResult, ...]
    binding: tuple[RuleResult, ...]
    claims_legal_accuracy: bool

    @property
    def hard_failures(self) -> tuple[RuleResult, ...]:
        """Return the binding hard rules that refuse a proposed assignment."""
        return tuple(row for row in self.binding if row.enforcement == "HARD" and row.result == "FAIL")


@dataclass
class MemoryLog:
    shifts: set = field(default_factory=set)
    rows: list = field(default_factory=list)

    def shift_exists(self, tenant_id, shift_id) -> bool:
        return (str(tenant_id), str(shift_id)) in self.shifts

    def insert(self, row: dict) -> None:
        self.rows.append(row)

    def latest(self, tenant_id, shift_id, employee_id, rule_id):
        matched = [
            row for row in self.rows
            if row["tenant_id"] == str(tenant_id)
            and row["shift_id"] == shift_id
            and row["employee_id"] == employee_id
            and row["rule_id"] == rule_id
        ]
        return max(matched, key=lambda row: row["evaluated_at"]) if matched else None


def vocab_key(metric, operator, unit) -> tuple[str, str, str]:
    return (metric or "", operator or "", unit or "")


def evaluate(proposal: Proposal, *, snapshot: Snapshot | None = None, persist: bool = False,
             clock: datetime | None = None, dsn: str | None = None, log: MemoryLog | None = None,
             conn=None, supervision: Supervision | None = None) -> Evaluation:
    if proposal.breaks is None:
        raise ComplianceConfigError("breaks is required; pass [] when no break is scheduled")
    _validate_proposal_times(proposal)
    if snapshot is None:
        snapshot = load_snapshot(proposal, dsn=dsn) if conn is None else load_scoped_snapshot(conn, proposal)
    evaluation = judge(snapshot, proposal, supervision=supervision)
    if persist:
        when = clock or datetime.now(ZoneInfo("UTC"))
        if conn is not None:
            if log is not None or dsn is not None:
                raise ValueError("conn cannot be combined with dsn or log")
            _require_scoped_session(conn, proposal, roles=("app_rw",))
            _write_rule_evals(conn, proposal, [_log_row(proposal, result, when) for result in evaluation.results])
        else:
            _persist(proposal, evaluation, when, dsn=dsn, log=log)
    return evaluation


def reconcile_coverage(rules, coverage_rows) -> None:
    known = {rule.rule_id for rule in rules}
    for row in coverage_rows:
        text = " ".join(str(row.get(key) or "") for key in ("description", "value", "basis"))
        if not re.search(r"\bLAW\b", text, re.I):
            continue
        cited = [item for item in LAW_ID.findall(text) if item != row.get("rule_id")]
        if not cited:
            raise CoverageConflict(f"{row.get('rule_id')} is LAW but cites no labor rule")
        for rule_id in cited:
            if rule_id not in known:
                raise CoverageConflict(f"{row.get('rule_id')} cites missing rule {rule_id}")
            rule = next(item for item in rules if item.rule_id == rule_id)
            if rule.enforcement not in BLOCKING_ENFORCEMENT:
                raise CoverageConflict(
                    f"{row.get('rule_id')} is LAW but {rule_id} enforcement is {rule.enforcement}"
                )


def judge(
    snapshot: Snapshot, proposal: Proposal, *, supervision: Supervision | None = None,
) -> Evaluation:
    if not snapshot.timezone or not snapshot.rules:
        raise ComplianceUnavailable("no timezone or no rules; refusing to treat the shift as legal")
    # Vocabulary must be understood before person-specific filters can hide a
    # binding rule, but historical and foreign-jurisdiction rows cannot bind.
    shift_day = proposal.start_at.astimezone(ZoneInfo(snapshot.timezone)).date()
    unknown = [
        rule.rule_id for rule in snapshot.rules
        if _in_force(rule, shift_day)
        and _jurisdiction_ok(rule, snapshot.jurisdictions)
        and vocab_key(rule.metric, rule.operator, rule.unit) not in EVALUABLE_VOCABULARY
    ]
    if unknown:
        raise ComplianceConfigError(f"unsupported rule vocabulary: {unknown}")
    if snapshot.employee.dob is None:
        raise ComplianceUnavailable(f"employee {proposal.employee_id} has no dob")
    zone = ZoneInfo(snapshot.timezone)
    if snapshot.employee.is_enrolled and shift_day not in snapshot.days:
        raise ComplianceUnavailable(
            f"enrolled employee {proposal.employee_id} has no school_calendar_days row for {shift_day}"
        )
    age = age_on(snapshot.employee.dob, shift_day)
    applicable = []
    for rule in snapshot.rules:
        if not _in_force(rule, shift_day):
            continue
        if not _jurisdiction_ok(rule, snapshot.jurisdictions):
            continue
        if not _age_ok(rule, age):
            continue
        if not _flag_ok(rule, snapshot.employer_flags):
            continue
        if not _school_ok(rule, snapshot, shift_day):
            continue
        if not _day_ok(rule, snapshot, shift_day):
            continue
        if not _season_ok(rule, shift_day, snapshot.labor_days):
            continue
        if not _trigger_ok(rule, proposal):
            continue
        applicable.append(rule)
    _require_context(applicable, proposal)
    results = []
    for rule in sorted(applicable, key=lambda item: (item.rule_id, item.effective_from)):
        waiver = _waiver(rule, snapshot.waivers, proposal.employee_id, shift_day)
        if (
            waiver and rule.waivable_by_consent
            and rule.rule_id not in NON_WAIVABLE_BY_CONSENT_RULES
            and rule.metric != SUPERVISION_VOCABULARY[0]
        ):
            results.append(_result(rule, "PASS", None, f"{rule.rule_id} waived by {waiver.waiver_id}", waiver.waiver_id))
            continue
        results.append(_judge_rule(rule, snapshot, proposal, zone, shift_day, supervision))
    return Evaluation(
        results=tuple(results),
        binding=tuple(_binding(results)),
        claims_legal_accuracy=bool(results) and all(row.verification_status == "VERIFIED" for row in results),
    )


def incremental_claim_premiums(
    snapshot: Snapshot, proposal: Proposal, evaluation: Evaluation,
) -> tuple[tuple[str, str], ...]:
    """Price the net increase in supported, verified obligations from adding one shift."""
    proposed, *prior = _shifts(proposal)
    weekly_key = ("hours_per_week", "TRIGGER_WHEN_GT", "MULTIPLIER")
    weekly_policy = tuple(rule for rule in snapshot.rules
                          if vocab_key(rule.metric, rule.operator, rule.unit) == weekly_key)
    weekly = [result for result in evaluation.results if result.metric == weekly_key[0]
              and any(rule.rule_id == result.rule_id for rule in weekly_policy)]
    if len(weekly) > 1:
        raise ComplianceUnavailable("Overlapping overtime policies need premium reconciliation.")
    existing_cost = Decimal(0)
    if weekly and prior:
        current, = weekly
        zone = ZoneInfo(snapshot.timezone)
        ordered = sorted(prior, key=lambda span: _utc(span.start))
        if any(_utc(left.end) > _utc(right.start) for left, right in zip(ordered, ordered[1:], strict=False)):
            raise ComplianceUnavailable("Overlapping published shifts need premium reconciliation.")
        for span in prior:
            # Anchor the pre-change week to a real scheduled shift. Its applicable overtime
            # rule must match the proposed shift's policy before we deduct a prior obligation.
            baseline = replace(proposal, start_at=span.start, end_at=span.end, shift_id=span.shift_id,
                               week_shifts=prior, schedule_change=False, breaks=[])
            comparison = judge(replace(snapshot, rules=weekly_policy), baseline).results
            if len(comparison) != 1:
                raise ComplianceUnavailable("The overtime policy changed within the workweek.")
            previous, = comparison
            if (previous.rule_id, previous.bound, previous.waived_by, previous.verification_status) != (
                current.rule_id, current.bound, current.waived_by, "VERIFIED",
            ):
                raise ComplianceUnavailable("The overtime policy changed within the workweek.")
            day = span.start.astimezone(zone).date()
            proposed_day = proposal.start_at.astimezone(zone).date()
            if not any(rule.rule_id == current.rule_id and _in_force(rule, day) and _in_force(rule, proposed_day)
                       for rule in weekly_policy):
                raise ComplianceUnavailable("The overtime rule version changed within the workweek.")
            existing_cost = previous.premium_cost_usd or Decimal(0)
    span_cost = _prior_workday_premium(snapshot, proposal, evaluation, proposed, prior)
    premiums = []
    for result in evaluation.binding:
        if result.result != "PREMIUM":
            continue
        amount = result.premium_cost_usd
        if amount is None or not amount.is_finite() or amount < 0 or result.verification_status != "VERIFIED":
            raise ComplianceUnavailable("The premium cannot be calculated from verified rules.")
        if result.metric == weekly_key[0]:
            amount -= existing_cost
        elif result.metric == "span_hours":
            amount -= span_cost
        if amount < 0:
            raise ComplianceUnavailable("The prior premium exceeds the proposed premium.")
        if amount:
            premiums.append((result.rule_id, str(amount)))
    return tuple(sorted(premiums))


def _prior_workday_premium(
    snapshot: Snapshot, proposal: Proposal, evaluation: Evaluation, proposed: ShiftSpan, prior: list[ShiftSpan],
) -> Decimal:
    span_key = ("span_hours", "TRIGGER_WHEN_GT", "HOURS")
    policy = tuple(rule for rule in snapshot.rules
                   if vocab_key(rule.metric, rule.operator, rule.unit) == span_key
                   and _jurisdiction_ok(rule, snapshot.jurisdictions))
    zone = ZoneInfo(snapshot.timezone)
    day = proposed.start.astimezone(zone).date()
    end_day = proposed.end.astimezone(zone).date()
    if end_day > day and any(
        rule.effective_from <= end_day and (rule.effective_to is None or rule.effective_to > day)
        for rule in policy
    ):
        raise ComplianceUnavailable("The workday premium cannot be reconciled across multiple workdays.")

    applicable = [row for row in evaluation.results if row.metric == span_key[0]]
    if not applicable:
        return Decimal(0)
    if len(applicable) != 1:
        raise ComplianceUnavailable("The workday premium policy is ambiguous.")
    current, = applicable
    if current.verification_status != "VERIFIED":
        raise ComplianceUnavailable("The premium cannot be calculated from verified rules.")

    workday = [span for span in prior if _spans_day(span, zone, day)]
    ordered = sorted([proposed, *workday], key=lambda span: _utc(span.start))
    # F10 anchors policy to the shift's start date. A span across dates can affect
    # multiple workdays, whose existing obligations cannot be inferred from this quote.
    if any(span.start.astimezone(zone).date() != day or span.end.astimezone(zone).date() != day
           for span in ordered):
        raise ComplianceUnavailable("The workday premium cannot be reconciled across multiple workdays.")
    if any(_utc(left.end) > _utc(right.start) for left, right in zip(ordered, ordered[1:], strict=False)):
        raise ComplianceUnavailable("Overlapping published shifts need premium reconciliation.")
    if current.result == "PASS":
        return Decimal(0)
    if current.result != "PREMIUM":
        raise ComplianceUnavailable("The workday premium policy cannot be priced.")
    versions = [rule for rule in policy if rule.rule_id == current.rule_id and _in_force(rule, day)]
    if len(versions) != 1 or " ".join(_norm(versions[0].consequence).split()) != (
        "add 1 hr pay at basic minimum wage"
    ):
        raise ComplianceUnavailable("The spread premium terms do not match the modeled one-hour obligation.")

    # F10's snapshot floor is an unscoped maximum. Deduct a prior obligation only
    # when the same price is supported by the applicable, verified rate rules.
    floors = [row for row in evaluation.results if row.metric == "rate" and row.bound is not None]
    if (not floors or len({row.rule_id for row in floors}) != len(floors)
            or any(row.verification_status != "VERIFIED" or row.enforcement != "HARD"
                   or not row.bound.is_finite() or row.bound <= 0 for row in floors)
            or max(row.bound for row in floors) != snapshot.wage_floor):
        raise ComplianceUnavailable("The premium requires a verified workday wage floor.")
    if not workday:
        return Decimal(0)

    anchor = workday[0]
    baseline = replace(proposal, start_at=anchor.start, end_at=anchor.end, shift_id=anchor.shift_id,
                       week_shifts=workday, schedule_change=False, breaks=[])
    comparison = judge(replace(snapshot, rules=policy), baseline).results
    if len(comparison) != 1:
        raise ComplianceUnavailable("The prior workday premium policy is ambiguous.")
    previous, = comparison
    if (previous.rule_id, previous.bound, previous.waived_by, previous.verification_status) != (
        current.rule_id, current.bound, current.waived_by, "VERIFIED",
    ):
        raise ComplianceUnavailable("The workday premium policy changed.")
    if previous.result == "PASS":
        return Decimal(0)
    amount = previous.premium_cost_usd
    if previous.result != "PREMIUM" or amount is None or not amount.is_finite() or amount < 0:
        raise ComplianceUnavailable("The prior workday premium cannot be priced.")
    return amount


def load_snapshot(proposal: Proposal, *, dsn: str | None = None) -> Snapshot:
    import psycopg

    url = dsn or os.environ.get("DATABASE_URL") or "postgresql://coffeeshop:coffeeshop@localhost:5432/coffeeshop"
    with psycopg.connect(url) as conn, conn.transaction():
        prepare_session(conn, proposal.tenant_id)
        return _read_snapshot(conn, proposal)


def load_scoped_snapshot(conn, proposal: Proposal) -> Snapshot:
    """Read with the caller's transaction-local RLS context."""
    _require_scoped_session(conn, proposal, roles=("app_ro", "app_rw"))
    return _read_snapshot(conn, proposal)


def _require_scoped_session(conn, proposal: Proposal, *, roles: tuple[str, ...]) -> None:
    if conn.autocommit or conn.info.transaction_status != 2:
        raise ComplianceUnavailable("compliance requires an active scoped transaction")
    role, tenant = conn.execute(
        "SELECT current_user, current_setting('app.tenant_id', true)"
    ).fetchone()
    if role not in roles or tenant != proposal.tenant_id:
        raise ComplianceUnavailable("compliance session does not match the proposal tenant or role")


def prepare_session(conn, tenant_id: str) -> None:
    if not tenant_id:
        raise ComplianceUnavailable("tenant_id is required")
    if getattr(conn, "autocommit", False) or getattr(getattr(conn, "info", None), "transaction_status", None) != 2:
        raise ComplianceUnavailable("prepare_session requires an active transaction with autocommit disabled")
    try:
        conn.execute("SET LOCAL ROLE app_rw")
    except Exception as exc:
        raise ComplianceUnavailable(f"SET ROLE app_rw failed: {exc}") from exc
    who = conn.execute("SELECT current_user").fetchone()[0]
    if who != "app_rw":
        raise ComplianceUnavailable(f"refusing to evaluate as {who}; RLS would be bypassed")
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _read_snapshot(conn, proposal: Proposal) -> Snapshot:
    tenant = conn.execute(
        "SELECT timezone, jurisdiction FROM tenants WHERE id = %s", (proposal.tenant_id,)
    ).fetchone()
    if tenant is None:
        raise ComplianceUnavailable(f"tenant {proposal.tenant_id} not visible")
    employers = conn.execute(
        "SELECT employer_id, fww_covered FROM employer_config"
    ).fetchall()
    if proposal.employer_id:
        employers = [row for row in employers if row[0] == proposal.employer_id]
    if len(employers) != 1:
        raise ComplianceUnavailable(f"expected one employer_config row, found {len(employers)}")
    employee = conn.execute(
        """SELECT employee_id, dob, hourly_rate, is_enrolled, has_other_employer, food_protection_cert
           FROM employees WHERE employee_id = %s""",
        (proposal.employee_id,),
    ).fetchone()
    if employee is None or employee[1] is None:
        raise ComplianceUnavailable(f"employee {proposal.employee_id} not visible or has no dob")
    rules = tuple(_rule_from_row(row) for row in conn.execute(
        """SELECT rule_id, jurisdiction, enforcement, applies_age_min, applies_age_max,
                  applies_school_status, applies_day_type, applies_season, requires_employer_flag,
                  metric, operator, value_num, value_text, unit, consequence, waivable_by_consent,
                  waiver_doc_required, priority, effective_from, effective_to, verification_status
           FROM labor_rules"""
    ).fetchall())
    waivers = tuple(
        Waiver(row[0], row[1], row[2], row[3], row[4], row[5])
        for row in conn.execute(
            """SELECT waiver_id, employee_id, rule_id, valid_from, valid_to, doc_reference
               FROM consent_waivers WHERE employee_id = %s""",
            (proposal.employee_id,),
        ).fetchall()
    )
    days = {}
    if employee[3]:
        cal = conn.execute(
            "SELECT school_calendar_id FROM employees WHERE employee_id = %s", (proposal.employee_id,)
        ).fetchone()[0]
        for row in conn.execute(
            """SELECT date, in_session, day_before_school_day FROM school_calendar_days
               WHERE calendar_id = %s""",
            (cal,),
        ).fetchall():
            days[row[0]] = DayFacts(bool(row[1]), bool(row[2]))
    labor_days = {}
    for (holiday_date,) in conn.execute(
        "SELECT DISTINCT date FROM holidays WHERE holiday = 'Labor Day'"
    ).fetchall():
        if holiday_date.year in labor_days and labor_days[holiday_date.year] != holiday_date:
            raise ComplianceConfigError(f"two Labor Day dates in {holiday_date.year}")
        labor_days[holiday_date.year] = holiday_date
    floors = [rule.value_num for rule in rules if rule.metric == "rate" and rule.operator == ">=" and rule.value_num is not None]
    parts = tuple(part for part in str(tenant[1]).split("+") if part)
    return Snapshot(
        tenant_id=str(proposal.tenant_id),
        timezone=tenant[0],
        jurisdictions=parts,
        employer_flags={"fww_covered": bool(employers[0][1])},
        employee=Employee(employee[0], employee[1], Decimal(employee[2]), bool(employee[3]), employee[4], bool(employee[5])),
        rules=rules,
        waivers=waivers,
        days=days,
        labor_days=labor_days,
        wage_floor=max(floors) if floors else None,
        station_duties=_read_station_duties(conn, proposal),
        station_location=_read_station_locations(conn),
    )


def _read_station_locations(conn) -> dict[str, int]:
    """Canonical ``station_id -> location_id`` for the RLS-scoped tenant (BUG-096).

    The occupation path binds duty evidence to this canonical store and fails closed on a cross-store
    or nonexistent assignment station, so a wrong-store evidence row or an invalid shift station
    reference can never broaden a minor's eligibility. Stations without a store (``location_id IS
    NULL``) are excluded: they cannot anchor evidence, so an assignment to one fails closed. One query
    per snapshot (cached per tenant/employer/employee by the solver and publish gate) — no N+1.
    """
    return {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT station_id, location_id FROM stations WHERE location_id IS NOT NULL"
        ).fetchall()
    }


def _read_station_duties(conn, proposal) -> tuple[StationDutyEvidence, ...]:
    """Load the tenant's source-bound duty/equipment evidence in one RLS-scoped query (CS-021c).

    One query per snapshot (which is cached per tenant/employer/employee by the solver and publish
    gate), so repeated assignments at the same station do not re-query — there is no per-candidate
    N+1. Evidence for every store is read here and filtered to the proposal's store/station at
    evaluation time, so a snapshot reused across a tenant's locations stays correct. RLS confines the
    rows to the authenticated tenant; a cross-tenant row is never visible. The tables are provisioned
    only by the reviewed-operations role, so an unprovisioned install simply reads nothing and the
    conservative role-title path is used.
    """
    rows = conn.execute(
        """SELECT e.evidence_id, e.location_id, e.station_id, e.complete, e.valid_from, e.valid_to,
                  e.provenance, e.archived, f.duty_code, f.device_class
           FROM minor_duty_evidence e
           LEFT JOIN minor_duty_fact f ON (f.tenant_id, f.evidence_id) = (e.tenant_id, e.evidence_id)
           ORDER BY e.evidence_id"""
    ).fetchall()
    headers: dict = {}
    duties: dict = {}
    for row in rows:
        evidence_id = row[0]
        if evidence_id not in headers:
            headers[evidence_id] = row[1:8]
            duties[evidence_id] = []
        if row[8] is not None:
            duties[evidence_id].append(DutyFact(
                tenant_id=str(proposal.tenant_id), location_id=row[1], station_id=row[2],
                duty_code=row[8], device_class=row[9], valid_from=row[4], valid_to=row[5],
                provenance=row[6], archived=bool(row[7]),
            ))
    evidence = []
    for evidence_id, (location_id, station_id, complete, valid_from, valid_to, provenance, archived) \
            in headers.items():
        evidence.append(StationDutyEvidence(
            tenant_id=str(proposal.tenant_id), location_id=location_id, station_id=station_id,
            duties=tuple(duties[evidence_id]), complete=bool(complete), valid_from=valid_from,
            valid_to=valid_to, provenance=provenance, archived=bool(archived),
        ))
    return tuple(evidence)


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


def _persist(proposal, evaluation, when, *, dsn, log):
    if proposal.shift_id is not None and log is not None and not log.shift_exists(proposal.tenant_id, proposal.shift_id):
        raise ShiftNotPersisted(proposal.shift_id)
    rows = [_log_row(proposal, result, when) for result in evaluation.results]
    if log is not None:
        for row in rows:
            log.insert(row)
        return
    import psycopg
    url = dsn or os.environ.get("DATABASE_URL") or "postgresql://coffeeshop:coffeeshop@localhost:5432/coffeeshop"
    with psycopg.connect(url) as conn, conn.transaction():
        prepare_session(conn, proposal.tenant_id)
        _write_rule_evals(conn, proposal, rows)


def _write_rule_evals(conn, proposal, rows):
    if proposal.shift_id is not None:
        found = conn.execute(
            "SELECT 1 FROM shifts WHERE shift_id = %s", (proposal.shift_id,)
        ).fetchone()
        if found is None:
            raise ShiftNotPersisted(proposal.shift_id)
    for row in rows:
        conn.execute(
            """INSERT INTO rule_eval_log
                   (tenant_id, schedule_id, shift_id, employee_id, rule_id, result,
                    premium_cost_usd, evaluated_at, agent, notes)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (row["tenant_id"], row["schedule_id"], row["shift_id"], row["employee_id"], row["rule_id"],
             row["result"], row["premium_cost_usd"], row["evaluated_at"], row["agent"], row["notes"]),
        )


def _log_row(proposal, result, when) -> dict:
    note = result.reason if not result.waived_by else f"{result.reason}; waived_by={result.waived_by}"
    return {
        "tenant_id": str(proposal.tenant_id),
        "schedule_id": proposal.schedule_id,
        "shift_id": proposal.shift_id,
        "employee_id": proposal.employee_id,
        "rule_id": result.rule_id,
        "result": result.result,
        "premium_cost_usd": result.premium_cost_usd,
        "evaluated_at": when,
        "agent": AGENT,
        "notes": note,
    }


def _validate_proposal_times(proposal) -> None:
    _validate_span_times(proposal.start_at, proposal.end_at, "shift")
    for index, item in enumerate(proposal.week_shifts or []):
        _validate_span_times(item.start, item.end, f"week_shifts[{index}]")
    for index, item in enumerate(proposal.breaks):
        _validate_span_times(item.start, item.end, f"breaks[{index}]")


def _validate_span_times(start, end, label) -> None:
    if start.tzinfo is None or start.utcoffset() is None:
        raise ComplianceConfigError(f"{label}.start must be timezone-aware")
    if end.tzinfo is None or end.utcoffset() is None:
        raise ComplianceConfigError(f"{label}.end must be timezone-aware")
    if end <= start:
        raise ComplianceConfigError(f"{label}.end must be after {label}.start")


def _judge_rule(rule, snapshot, proposal, zone, shift_day, supervision: Supervision | None) -> RuleResult:
    key = vocab_key(rule.metric, rule.operator, rule.unit)
    if key == ("role_eligibility", "", "ROLE"):
        return _role_eligibility(rule, proposal, snapshot, shift_day)
    if key == ("work_window", "BETWEEN", "TIME"):
        return _window(rule, proposal, zone)
    if key == ("hours_paid_min", ">=", "HOURS"):
        scheduled = _hours(proposal.start_at, proposal.end_at)
        paid = min(rule.value_num, scheduled)
        cost = _money(paid * snapshot.employee.hourly_rate)
        return _result(rule, "PREMIUM", cost, f"{rule.rule_id} call-in pay {paid}h x rate", None, rule.value_num)
    if key == ("process", "", "PROCESS"):
        # Employer may not require the employee to find cover as a condition of protected leave.
        # When cover IS required (the enforcement hazard), the applicability facts must be known and
        # consistent or we fail closed — we never silently skip the protection. A voluntary swap
        # (cover not required) is not a violation. The reason text is category-neutral: no cause.
        ctx = _essta_context(proposal)
        if proposal.requires_employee_to_find_cover:
            if ctx == "contradictory":
                raise ComplianceConfigError(
                    f"{rule.rule_id} contradictory leave facts: protected_leave is False but the call-out "
                    f"reason is a protected category; refusing to decide"
                )
            if ctx == "unknown":
                raise ComplianceUnavailable(
                    f"{rule.rule_id} cannot confirm protected-leave applicability while cover is required; "
                    f"refusing to skip the protection"
                )
            if ctx == "protected":
                return _result(rule, "FAIL", None, f"{rule.rule_id} employee on protected leave cannot be required to find cover", None)
            return _result(rule, "PASS", None, f"{rule.rule_id} ordinary non-protected change; finding cover may be required", None)
        return _result(rule, "PASS", None, f"{rule.rule_id} cover search stays with the agent", None)
    if key == SUPERVISION_VOCABULARY:
        if supervision is None or not supervision.covers(
            proposal.tenant_id, proposal.location_id, proposal.start_at, proposal.end_at,
        ):
            raise ComplianceUnavailable(f"{rule.rule_id} requires scoped supervisor and operating evidence")
        minimum = rule.value_num
        if minimum is None or not minimum.is_finite() or minimum <= 0 or minimum != minimum.to_integral_value():
            raise ComplianceConfigError(f"{rule.rule_id} requires a positive integer supervisor count")
        gap = supervision.first_gap(int(minimum))
        if gap is not None:
            reason = f"{rule.rule_id} supervisor coverage gap [{gap.start.isoformat()}, {gap.end.isoformat()})"
            return _result(rule, "FAIL", None, reason, None, minimum)
        return _result(rule, "PASS", None, f"{rule.rule_id} supervisor coverage is continuous", None, minimum)
    if key == ("certified_staff_on_site", ">=", "HEADCOUNT"):
        holders = [member for member in proposal.crew or [] if member.food_protection_cert]
        ok = len(holders) >= rule.value_num
        who = ",".join(str(member.employee_id) for member in holders) or "none"
        return _result(
            rule, "PASS" if ok else "FAIL", None,
            f"{rule.rule_id} certified_staff_on_site observed {len(holders)} bound >= {rule.value_num} holders {who}",
            None, rule.value_num,
        )
    if key == ("premium_amount", "", "USD"):
        raise ComplianceConfigError(f"{rule.rule_id} premium tiers are prose; refusing to invent an amount")
    if key == ("rest_hours_between_shifts", ">=", "HOURS"):
        gap = _rest_gap(proposal, zone)
        if gap >= rule.value_num:
            return _result(rule, "PASS", None, f"{rule.rule_id} rest {gap}h >= {rule.value_num}", None, rule.value_num)
        return _result(rule, "FAIL", None, f"{rule.rule_id} clopening rest {gap}h < {rule.value_num} without consent", None, rule.value_num)
    if key == ("advance_notice_days", ">=", "DAYS"):
        if proposal.posted_on is None:
            raise ComplianceConfigError(f"{rule.rule_id} requires posted_on")
        notice = (shift_day - proposal.posted_on).days
        ok = notice >= rule.value_num
        return _result(
            rule, "PASS" if ok else "FAIL", None,
            f"{rule.rule_id} notice {notice} days bound >= {rule.value_num}", None, rule.value_num,
        )
    if key == ("rate", ">=", "USD"):
        ok = snapshot.employee.hourly_rate >= rule.value_num
        return _result(
            rule, "PASS" if ok else "FAIL", None,
            f"{rule.rule_id} rate {snapshot.employee.hourly_rate} bound >= {rule.value_num}", None, rule.value_num,
        )
    if key == ("rate", "", ""):
        return _result(rule, "WARN", None, f"{rule.rule_id} not modeled ({rule.value_text or rule.consequence})", None)
    if key == ("break_minutes", ">=", "MINUTES"):
        return _meal(rule, proposal, zone)
    if key == ("hours_per_day", "<=", "HOURS"):
        observed = _day_hours(proposal, zone, shift_day)
        return _compare(rule, observed, f"{rule.rule_id} hours_per_day {observed}")
    if key == ("hours_per_week", "<=", "HOURS"):
        if rule.value_num is None:
            return _multiemployer(rule, snapshot)
        observed = _week_hours(proposal, zone)
        return _compare(rule, observed, f"{rule.rule_id} hours_per_week {observed}")
    if key == ("days_per_week", "<=", "DAYS"):
        observed = Decimal(len(_week_dates(proposal, zone)))
        return _compare(rule, observed, f"{rule.rule_id} days_per_week {observed}")
    if key == ("hours_per_week", "TRIGGER_WHEN_GT", "MULTIPLIER"):
        observed = _week_hours(proposal, zone)
        if observed <= rule.value_num:
            return _result(rule, "PASS", None, f"{rule.rule_id} hours_per_week {observed} <= {rule.value_num}", None, rule.value_num)
        if not rule.consequence or "1.5x" not in rule.consequence.replace(" ", ""):
            raise ComplianceConfigError(f"{rule.rule_id} overtime multiplier is not a structured 1.5x")
        # shortcut: the $25.50 OT floor stays prose until it is its own column.
        extra = _money((observed - rule.value_num) * snapshot.employee.hourly_rate * Decimal("0.5"))
        return _result(rule, "PREMIUM", extra, f"{rule.rule_id} overtime {observed - rule.value_num}h at 0.5x extra", None, rule.value_num)
    if key == ("span_hours", "TRIGGER_WHEN_GT", "HOURS"):
        observed = _span_hours(proposal, zone, shift_day)
        if observed <= rule.value_num:
            return _result(rule, "PASS", None, f"{rule.rule_id} span {observed}h <= {rule.value_num}", None, rule.value_num)
        if snapshot.wage_floor is None:
            raise ComplianceConfigError(f"{rule.rule_id} spread premium needs a rate >= wage-floor rule")
        return _result(rule, "PREMIUM", _money(snapshot.wage_floor), f"{rule.rule_id} spread {observed}h adds 1h at minimum wage", None, rule.value_num)
    raise ComplianceConfigError(f"no handler for {key}")


def _meal(rule, proposal, zone) -> RuleResult:
    start = proposal.start_at.astimezone(zone)
    end = proposal.end_at.astimezone(zone)
    text = _norm(rule.value_text)
    consequence = _norm(rule.consequence)
    # Exact elapsed hours for the ">6 hours" trigger: _hours rounds to 0.01h, which could let a
    # shift one second past six hours round down to 6.00 and miss the meal requirement. The trigger
    # must read "more than six hours" literally (CS-021 audit).
    length = _elapsed_hours(proposal.start_at, proposal.end_at)
    if text.startswith("start "):
        window = _clock_span(text)
        triggered = (length > 6 if ">6" in consequence else True) and _in_wrap(start.time(), window)
        if not triggered:
            return _result(rule, "PASS", None, f"{rule.rule_id} meal condition not met", None, rule.value_num)
        ok = _midway_break(proposal, rule.value_num) if "midway" in consequence else _break_minutes(proposal) >= rule.value_num
        return _result(rule, "PASS" if ok else "FAIL", None, f"{rule.rule_id} break_minutes bound >= {rule.value_num}", None, rule.value_num)
    window = _clock_span(text)
    before = re.search(r"before (\d{1,2}:\d{2}) to after (\d{1,2}:\d{2})", consequence)
    if before:
        day_start, day_end = _day_bounds(proposal, zone, start.date())
        triggered = day_start.time() < _clock(before.group(1)) and day_end.time() > _clock(before.group(2))
        if day_end.date() > start.date():
            triggered = day_start.time() < _clock(before.group(1))
    else:
        triggered = _spans(start, end, window) and (length > 6 if ">6" in consequence else True)
    if not triggered:
        return _result(rule, "PASS", None, f"{rule.rule_id} meal condition not met", None, rule.value_num)
    inside = _longest_break_in_window(proposal, zone, window)
    ok = inside >= rule.value_num
    return _result(rule, "PASS" if ok else "FAIL", None, f"{rule.rule_id} longest contiguous break inside window {inside} bound >= {rule.value_num}", None, rule.value_num)


def _permitted_roles(rule) -> frozenset[str]:
    """Parse the rule's pipe-separated permitted-role list, refusing an unusable value.

    Entries are checked against `ROLE_VOCABULARY`, which mirrors the `employees.role` CHECK
    constraint. That matters: without it, prose such as 'Restricted equipment/cooking tasks' would
    parse as a one-item allow-list and quietly return FAIL for every role, reporting a
    misconfigured rule as a legal verdict. An unreadable rule must be a configuration error.
    """
    roles = frozenset(part.strip() for part in (rule.value_text or "").split("|") if part.strip())
    unknown = sorted(roles - ROLE_VOCABULARY)
    if not roles or unknown:
        raise ComplianceConfigError(
            f"{rule.rule_id} value_text must be a pipe-separated list of roles drawn from "
            f"{sorted(ROLE_VOCABULARY)}, got {rule.value_text!r}"
        )
    return roles


# The one canonical rule whose role eligibility is evaluated by duty/equipment evidence (CS-021c).
# The boundary is deliberately narrow: ANY OTHER role_eligibility rule keeps its pure allow-list
# semantics, so trusted duty evidence can never silently override a separate policy's role list
# (BUG-094). A tenant fork that renames the rule simply keeps the allow-list until it, too, is named.
MINOR_OCCUPATION_RULE_ID = "FED-MINOR-1415-OCCUPATION"

# CS-021c duty/equipment classification — SYNTHETIC and illustrative, NOT an approved encoding of
# 29 CFR §570.33/§570.34. OPERATIONS (what the minor does) and DEVICES (the machine) are SEPARATE
# typed vocabularies (BUG-095): a duty's `duty_code` is looked up only in OPERATIONS and its
# `device_class` only in DEVICES, so a device identifier in the operation field authorizes nothing and
# vice versa. An operation flagged `requires_device` is a machine task that is lawful only with a
# known, PERMITTED device whose `operation` matches. §570.34(i) permits "coffee grinders, automatic
# coffee machines"; §570.33(e) prohibits power-driven food grinders. An unrecognized token is UNKNOWN
# and never assumed permitted. This is why the rule stays VERIFY (see docs/sdd-cs021c.md).
# OPERATIONS: duty_code -> (verdict, citation, requires_device)
OPERATIONS: dict[str, tuple[str, str, bool]] = {
    "cashiering": ("PERMITTED", "29 CFR 570.34(d)", False),
    "price_marking": ("PERMITTED", "29 CFR 570.34(e)", False),
    "bagging_carryout": ("PERMITTED", "29 CFR 570.34(f)", False),
    "operate_coffee_equipment": ("PERMITTED", "29 CFR 570.34(i)", True),
    "power_food_grinder": ("RESTRICTED", "29 CFR 570.33(e)", True),
    "commercial_mixer": ("RESTRICTED", "29 CFR 570.33(e)", True),
    "baking_cooking": ("RESTRICTED", "29 CFR 570.33(c)", False),
}
# DEVICES: device_class -> (verdict, citation, operation it is reviewed for)
DEVICES: dict[str, tuple[str, str, str]] = {
    "automatic_coffee_machine": ("PERMITTED", "29 CFR 570.34(i)", "operate_coffee_equipment"),
    "coffee_grinder_automatic": ("PERMITTED", "29 CFR 570.34(i)", "operate_coffee_equipment"),
    "power_food_grinder": ("RESTRICTED", "29 CFR 570.33(e)", "power_food_grinder"),
    "commercial_mixer": ("RESTRICTED", "29 CFR 570.33(e)", "commercial_mixer"),
}


def classify_duty(duty: DutyFact) -> tuple[str, str | None]:
    """Classify one duty as PERMITTED / RESTRICTED / UNKNOWN with its source citation.

    The operation (`duty_code`) is validated against OPERATIONS and the device (`device_class`) against
    DEVICES — never interchangeably (BUG-095). A restricted operation denies outright. A permitted
    equipment operation requires a known, PERMITTED, compatible device: a missing, unknown, restricted
    or incompatible device is not permitted and is never rescued by the operation. A permitted
    non-equipment operation must carry NO device (a device there is an incompatible field).
    """
    op = OPERATIONS.get(duty.duty_code)
    if op is None:
        return "UNKNOWN", None  # unknown operation (incl. a device identifier misused as an operation)
    op_verdict, op_citation, requires_device = op
    if op_verdict != "PERMITTED":
        return op_verdict, op_citation
    if not requires_device:
        if duty.device_class is not None:
            return "UNKNOWN", op_citation  # a device on a non-equipment operation is incompatible
        return "PERMITTED", op_citation
    if duty.device_class is None:
        return "UNKNOWN", op_citation  # an equipment operation needs an identified reviewed device
    device = DEVICES.get(duty.device_class)
    if device is None:
        return "UNKNOWN", None  # unknown device
    dev_verdict, dev_citation, dev_operation = device
    if dev_verdict != "PERMITTED":
        return dev_verdict, dev_citation
    if dev_operation != duty.duty_code:
        return "UNKNOWN", None  # device reviewed for a different operation
    return "PERMITTED", op_citation or dev_citation


def _active_evidence(snapshot, proposal, station_id, shift_day):
    """Every active (in-force, non-archived, scoped) evidence row for a station — any completeness.

    Matched only on the authenticated tenant/store, so a cross-tenant or cross-store row is invisible.
    INCOMPLETE rows are included on purpose (BUG-095): a known restriction in an active, scoped record
    stays binding even when the record is incomplete. More than one row is a *conflict*; all are
    returned so a known restricted/unknown duty in any of them is honored — a conflict or an
    incomplete record must never erase a denial (BUG-094/BUG-095).
    """
    return [
        evidence for evidence in snapshot.station_duties
        if evidence.tenant_id == proposal.tenant_id
        and evidence.location_id == proposal.location_id
        and evidence.station_id == station_id
        and not evidence.archived
        and evidence.valid_from <= shift_day
        and (evidence.valid_to is None or shift_day < evidence.valid_to)
    ]


def _minor_duty_verdict(rule, proposal, snapshot, shift_day):
    """Decide the minor-occupation rule from duty evidence, or return None to defer to the allow-list.

    Precedence (BUG-094/BUG-095):
    1. A known restricted/unknown duty in ANY active evidence row at ANY assignment station FAILs and
       binds — retained even when another station is missing, empty, incomplete or conflicting. A
       missing station, an empty record or an incomplete record can never erase that fact.
    2. Eligibility broadens to PASS only for a COMPLETE, consistent, non-empty, fully-permitted
       assignment: every station has EXACTLY ONE active row, that row is complete, lists at least one
       duty, and every operation and device is permitted. A partial, incomplete or conflicting record
       never broadens.
    3. Otherwise (wholly absent, partial, incomplete, empty or conflicting evidence with no known
       denial) defer to the conservative role-title allow-list by returning None. That fallback can
       never erase a denial, because a denial already returned in step 1.
    """
    # Fail closed on an unsupported station reference (BUG-096). When the canonical station->store map
    # is loaded, every assignment station must be a canonical station of the proposal's store. A
    # station absent from the map (nonexistent/archived) or mapped to a DIFFERENT store (a cross-store
    # reference) cannot have its duties verified for this assignment: deny and bind, rather than trust
    # a self-reported evidence row's store or fall through to the role-title allow-list. The map is
    # read from canonical facts, so request/role/free text cannot assert a station is at this store.
    if snapshot.station_location:
        for station in proposal.assignment_stations:
            if snapshot.station_location.get(station) != proposal.location_id:
                return _result(
                    rule, "FAIL", None,
                    f"{rule.rule_id} assignment station {station!r} is not a station of store "
                    f"{proposal.location_id} (unsupported station reference)", None)
    per_station = {station: _active_evidence(snapshot, proposal, station, shift_day)
                   for station in proposal.assignment_stations}
    for rows in per_station.values():
        for evidence in rows:
            for duty in evidence.duties:
                verdict, citation = classify_duty(duty)
                if verdict != "PERMITTED":
                    where = f" {citation}" if citation else ""
                    return _result(rule, "FAIL", None,
                                   f"{rule.rule_id} duty {duty.duty_code!r} is {verdict.lower()} "
                                   f"for this age band{where}", None)
    broadens = all(len(rows) == 1 and rows[0].complete and rows[0].duties
                   for rows in per_station.values())
    if broadens:
        return _result(rule, "PASS", None,
                       f"{rule.rule_id} every assignment duty is permitted for this age band", None)
    return None


def _role_eligibility(rule, proposal, snapshot, shift_day) -> RuleResult:
    """Permit a minor's assignment by duty evidence when it is complete and trusted, else by role title.

    The role-title list is an allow-list on purpose: a role the rule does not name is blocked rather
    than assumed legal. For the one canonical minor-occupation rule, CS-021c layers source-bound
    duty/equipment evidence on top (``_minor_duty_verdict``): a known restricted/unknown duty denies,
    and complete consistent permitted evidence can permit a job the title list would block. Any OTHER
    role_eligibility rule, and the absent/partial/conflicting evidence cases, use the conservative
    allow-list unchanged. The rule config is always validated, so an unreadable value_text is a
    configuration error on either path.
    """
    permitted = _permitted_roles(rule)
    if rule.rule_id == MINOR_OCCUPATION_RULE_ID and proposal.assignment_stations:
        verdict = _minor_duty_verdict(rule, proposal, snapshot, shift_day)
        if verdict is not None:
            return verdict
    role = (proposal.role or "").strip()
    allowed = role in permitted
    return _result(
        rule, "PASS" if allowed else "FAIL", None,
        f"{rule.rule_id} role {role!r} {'is' if allowed else 'is not'} permitted for this age band "
        f"(permitted: {', '.join(sorted(permitted))})",
        None,
    )


def _window(rule, proposal, zone) -> RuleResult:
    start = proposal.start_at.astimezone(zone)
    end = proposal.end_at.astimezone(zone)
    open_m, close_m = _clock_span(rule.value_text or "")
    start_m = _minutes(start.time())
    end_m = _minutes(end.time()) + (1440 if end.date() > start.date() else 0)
    ok = start_m >= open_m and end_m <= close_m
    return _result(
        rule, "PASS" if ok else "FAIL", None,
        f"{rule.rule_id} work_window {start.strftime('%H:%M')}-{end.strftime('%H:%M')} bound {rule.value_text}",
        None,
    )


def _multiemployer(rule, snapshot) -> RuleResult:
    flag = snapshot.employee.has_other_employer
    if flag is None:
        raise ComplianceConfigError(f"{rule.rule_id} requires has_other_employer")
    if flag:
        return _result(rule, "FAIL", None, f"{rule.rule_id} outside hours are unattested; combined cap cannot be checked", None)
    return _result(rule, "PASS", None, f"{rule.rule_id} no outside employer", None)


def _compare(rule, observed, label) -> RuleResult:
    ok = _op(rule.operator, observed, rule.value_num)
    return _result(
        rule, "PASS" if ok else "FAIL", None,
        f"{label} bound {rule.operator} {rule.value_num}", None, rule.value_num,
    )


def _binding(results: list[RuleResult]) -> list[RuleResult]:
    hard = [row for row in results if row.result == "FAIL" and row.enforcement == "HARD"]
    chosen = {}
    for row in hard:
        current = chosen.get(row.metric)
        if current is None or _stricter(row, current):
            chosen[row.metric] = row
    premiums = [row for row in results if row.result == "PREMIUM"]
    process = [row for row in results if row.result == "FAIL" and row.enforcement == "PROCESS"]
    return list(chosen.values()) + premiums + process


def _stricter(row, other) -> bool:
    if row.bound is None or other.bound is None or row.bound == other.bound:
        return row.priority > other.priority
    # A maximum is stricter when smaller; a minimum is stricter when larger.
    return row.bound < other.bound if _is_max(row) else row.bound > other.bound


def _is_max(row) -> bool:
    return row.metric in {"hours_per_day", "hours_per_week", "days_per_week", "span_hours"}


def _result(rule, result, cost, reason, waived, bound=None) -> RuleResult:
    if result not in RESULTS:
        raise ComplianceConfigError(result)
    return RuleResult(
        rule.rule_id, result, cost, reason, rule.verification_status, waived,
        rule.metric, rule.priority, rule.enforcement, bound,
    )


def _require_context(rules, proposal) -> None:
    metrics = {rule.metric for rule in rules}
    if metrics & WEEKLY_METRICS and (proposal.week_shifts is None or not proposal.week_complete):
        raise ComplianceConfigError("week_shifts and week_complete=true are required before weekly or rest rules can pass")
    if "certified_staff_on_site" in metrics and (proposal.crew is None or not proposal.crew_complete):
        raise ComplianceConfigError("crew and crew_complete=true are required before an on-site rule can pass")


def _trigger_ok(rule, proposal) -> bool:
    key = vocab_key(rule.metric, rule.operator, rule.unit)
    if key == ("hours_paid_min", ">=", "HOURS"):
        return proposal.sent_home
    if key == ("process", "", "PROCESS"):
        # Applicable when the employer requires finding cover (the hazard — then facts are checked and
        # fail closed in the handler) OR the absence is clearly protected leave (then it PASSes). An
        # ordinary schedule with no cover condition and no protected leave stays out of scope.
        return bool(proposal.requires_employee_to_find_cover) or _essta_context(proposal) == "protected"
    if key == ("premium_amount", "", "USD"):
        return proposal.schedule_change
    return True


def _essta_context(proposal) -> str:
    """Classify NYC-ESSTA no-replacement applicability: protected / ordinary / unknown / contradictory.

    `protected_leave` is the owning call-out/leave workflow's typed, cause-free signal (True protected,
    False ordinary, None unknown). The legacy `call_out_reason == "sick"` path is preserved as a
    protected signal. The sensitive cause is never inspected beyond the sick/safe category. Real
    booleans are required: a non-bool `protected_leave` or `requires_employee_to_find_cover` is a
    configuration error, not a truthy coercion.
    """
    if not isinstance(proposal.requires_employee_to_find_cover, bool):
        raise ComplianceConfigError("requires_employee_to_find_cover must be a real bool")
    pl = proposal.protected_leave
    if pl is not None and not isinstance(pl, bool):
        raise ComplianceConfigError("protected_leave must be a real bool or None")
    legacy_protected = proposal.call_out_reason == "sick"  # legacy sick reason = protected leave
    if pl is True:
        return "protected"
    if pl is False:
        return "contradictory" if legacy_protected else "ordinary"
    return "protected" if legacy_protected else "unknown"


def _in_force(rule, day) -> bool:
    if day < rule.effective_from:
        return False
    return rule.effective_to is None or day < rule.effective_to


def _jurisdiction_ok(rule, jurisdictions) -> bool:
    if not rule.jurisdiction:
        raise ComplianceConfigError("rule jurisdiction is null")
    return rule.jurisdiction == FEDERAL or rule.jurisdiction in jurisdictions


def _age_ok(rule, age) -> bool:
    if rule.applies_age_min is not None and age < rule.applies_age_min:
        return False
    return rule.applies_age_max is None or age <= rule.applies_age_max


def _flag_ok(rule, flags) -> bool:
    spec = (rule.requires_employer_flag or "").strip()
    if not spec:
        return True
    match = FLAG.fullmatch(spec)
    if not match:
        raise ComplianceConfigError(f"{rule.rule_id} has unreadable employer flag {spec!r}")
    name, want = match.group(1), match.group(2).upper() == "TRUE"
    if name not in flags or flags[name] is None:
        raise ComplianceConfigError(f"{rule.rule_id} flag {name} is missing")
    return flags[name] is want


def _school_ok(rule, snapshot, day) -> bool:
    status = (rule.applies_school_status or "ANY").upper()
    if status == "ANY":
        return True
    return status == _school_status(snapshot, day)


def _day_ok(rule, snapshot, day) -> bool:
    kind = (rule.applies_day_type or "ANY").upper()
    if kind == "ANY":
        return True
    if not snapshot.employee.is_enrolled:
        return kind == "NON_SCHOOL_DAY"
    facts = snapshot.days[day]
    if kind == "SCHOOL_DAY":
        return facts.in_session
    if kind == "NON_SCHOOL_DAY":
        return not facts.in_session
    if kind == "DAY_BEFORE_SCHOOL_DAY":
        return facts.day_before_school_day
    raise ComplianceConfigError(f"{rule.rule_id} has unknown day type {kind}")


def _school_status(snapshot, day) -> str:
    if not snapshot.employee.is_enrolled:
        return "NOT_ENROLLED"
    return "IN_SESSION" if snapshot.days[day].in_session else "NOT_IN_SESSION"


def _season_ok(rule, day, labor_days) -> bool:
    season = (rule.applies_season or "").strip()
    if not season:
        return True
    labor = labor_days.get(day.year)
    if labor is None:
        raise ComplianceConfigError(f"no Labor Day for {day.year}")
    text = _norm(season)
    if text == "jun 1 to labor day":
        return date(day.year, 6, 1) <= day <= labor
    if text == "jun 21 to labor day":
        return date(day.year, 6, 21) <= day <= labor
    if text == "labor day+1 to jun 20":
        return day >= labor + timedelta(days=1) or day <= date(day.year, 6, 20)
    raise ComplianceConfigError(f"{rule.rule_id} has unknown season {season!r}")


def _waiver(rule, waivers, employee_id, day):
    found = None
    for waiver in waivers:
        if waiver.employee_id != employee_id or waiver.rule_id != rule.rule_id:
            continue
        if day < waiver.valid_from or (waiver.valid_to is not None and day >= waiver.valid_to):
            continue
        if rule.waiver_doc_required and not (waiver.doc_reference or "").strip():
            continue
        found = waiver
    return found


def _op(operator, observed, bound) -> bool:
    if operator == "<=":
        return observed <= bound
    if operator == ">=":
        return observed >= bound
    if operator == "<":
        return observed < bound
    if operator == ">":
        return observed > bound
    if operator == "==":
        return observed == bound
    if operator == "!=":
        return observed != bound
    raise ComplianceConfigError(f"unknown operator {operator}")


def age_on(dob: date, day: date) -> int:
    return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))


def _hours(start, end) -> Decimal:
    return (Decimal((end - start).total_seconds()) / Decimal(3600)).quantize(Decimal("0.01"))


def _elapsed_hours(start, end) -> Decimal:
    """Exact elapsed hours (no rounding), for boundary triggers like s162's "more than six hours".

    Computed from UTC instants: subtracting two aware datetimes that share one ZoneInfo uses WALL time
    (Python ignores the common tzinfo), so a fall-back day's 00:00->06:00 would read 6h instead of the
    true 7h. Converting to UTC first yields real elapsed time across any DST transition (CS-021 audit).
    """
    return Decimal((_utc(end) - _utc(start)).total_seconds()) / Decimal(3600)


def _utc(dt) -> datetime:
    """The real instant, as a UTC datetime — the basis for every elapsed-time / clip / midpoint math."""
    return dt.astimezone(UTC)


def _money(amount) -> Decimal:
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _week_start(proposal, zone) -> date:
    if proposal.week_start:
        return proposal.week_start
    day = proposal.start_at.astimezone(zone).date()
    return day - timedelta(days=day.weekday())


def _shifts(proposal) -> list[ShiftSpan]:
    own = ShiftSpan(proposal.start_at, proposal.end_at, proposal.shift_id)
    others = []
    for span in proposal.week_shifts or []:
        if span.start == own.start and span.end == own.end:
            continue
        others.append(span)
    return [own, *others]


def _in_week(span, proposal, zone) -> bool:
    start = _week_start(proposal, zone)
    day = span.start.astimezone(zone).date()
    if not start <= day < start + timedelta(days=7):
        raise ComplianceConfigError(f"shift on {day} is outside week {start}")
    return True


def _week_hours(proposal, zone) -> Decimal:
    total = Decimal(0)
    for span in _shifts(proposal):
        _in_week(span, proposal, zone)
        total += _hours(span.start, span.end)
    total -= _break_hours(proposal)
    return max(total, Decimal(0))


def _day_hours(proposal, zone, day) -> Decimal:
    total = Decimal(0)
    for span in _shifts(proposal):
        if span.start.astimezone(zone).date() == day:
            total += _hours(span.start, span.end)
    if proposal.start_at.astimezone(zone).date() == day:
        total -= _break_hours(proposal)
    return max(total, Decimal(0))


def _week_dates(proposal, zone) -> set[date]:
    dates = set()
    for span in _shifts(proposal):
        _in_week(span, proposal, zone)
        dates.add(span.start.astimezone(zone).date())
    return dates


def _spans_day(span: ShiftSpan, zone: ZoneInfo, day: date) -> bool:
    return span.start.astimezone(zone).date() <= day <= span.end.astimezone(zone).date()


def _span_hours(proposal, zone, day) -> Decimal:
    overlapping = [(_utc(span.start), _utc(span.end)) for span in _shifts(proposal) if _spans_day(span, zone, day)]
    if not overlapping:
        return Decimal(0)
    earliest = min(item[0] for item in overlapping)
    latest = max(item[1] for item in overlapping)
    return _elapsed_hours(earliest, latest)


def _rest_gap(proposal, zone) -> Decimal:
    start = proposal.start_at.astimezone(zone)
    prior = [
        span.end.astimezone(zone)
        for span in (proposal.week_shifts or [])
        if span.end.astimezone(zone) <= start
    ]
    if not prior:
        return Decimal(24)
    return _hours(max(prior), start)


def _break_hours(proposal) -> Decimal:
    return sum((_hours(item.start, item.end) for item in proposal.breaks), Decimal(0))


def _break_minutes(proposal) -> Decimal:
    return _break_hours(proposal) * 60


def _midway_break(proposal, required) -> bool:
    """A single break of at least `required` minutes that covers the shift's temporal midpoint.

    CS-021 hardening: duration is exact elapsed time (seconds included) clipped to the shift span,
    so a break that runs past clock-out earns no credit for the overflow and a break entirely
    outside the shift cannot pass; the midpoint test uses the same clipped interval. s162(4)'s
    "at a time midway" is read strictly as covering the midpoint — this engine does not widen it
    to "near" the midpoint, which is why NY-MEAL-EARLY-LATE-START stays VERIFY (that placement
    latitude is an unsettled statutory edge, not ours to invent). All math is on UTC instants, so a
    shift or break spanning a DST transition measures real elapsed time, not wall time (CS-021 audit).
    """
    shift_start = _utc(proposal.start_at)
    shift_end = _utc(proposal.end_at)
    mid = shift_start + (shift_end - shift_start) / 2
    for item in proposal.breaks:
        lo = max(_utc(item.start), shift_start)
        hi = min(_utc(item.end), shift_end)
        if lo <= mid <= hi and Decimal((hi - lo).total_seconds()) / Decimal(60) >= required:
            return True
    return False


def _longest_break_in_window(proposal, zone, window) -> Decimal:
    """Longest SINGLE contiguous break overlapping the clock `window`, in exact minutes.

    s162(2)/(3) require one meal period of a minimum length, not a sum of scraps: two 10-minute
    breaks are not a 20-minute meal, so this returns the maximum of the per-break clipped durations,
    never their total. Each break is clipped to the intersection of (the window on the shift's local
    start date) and (the proposal's own shift span), so overlapping or duplicated break rows cannot
    inflate the result, a break on another local date (an overnight fold) contributes nothing, and a
    break reaching outside the shift earns no credit for the overflow. The configured clock window is
    materialized in LOCAL time (17:00-19:00 is a wall-clock window) and then every interval is reduced
    to UTC instants, so clipping and duration are real elapsed time across a DST transition and a
    19-minute-59-second break cannot round up to 20 minutes (CS-021 audit).
    """
    local_midnight = proposal.start_at.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    win_start = _utc(local_midnight + timedelta(minutes=window[0]))
    win_end = _utc(local_midnight + timedelta(minutes=window[1]))
    shift_start = _utc(proposal.start_at)
    shift_end = _utc(proposal.end_at)
    best = Decimal(0)
    for item in proposal.breaks:
        lo = max(_utc(item.start), win_start, shift_start)
        hi = min(_utc(item.end), win_end, shift_end)
        if hi > lo:
            best = max(best, Decimal((hi - lo).total_seconds()) / Decimal(60))
    return best


def _day_bounds(proposal, zone, day):
    spans = [span for span in _shifts(proposal) if span.start.astimezone(zone).date() == day or span.end.astimezone(zone).date() == day]
    start = min(span.start.astimezone(zone) for span in spans)
    end = max(span.end.astimezone(zone) for span in spans)
    return start, end


def _spans(start, end, window) -> bool:
    return _minutes(start.time()) < window[1] and (_minutes(end.time()) + (1440 if end.date() > start.date() else 0)) > window[0]


def _in_wrap(value, window) -> bool:
    minute = _minutes(value)
    if window[0] <= window[1]:
        return window[0] <= minute <= window[1]
    return minute >= window[0] or minute <= window[1]


def _clock_span(text) -> tuple[int, int]:
    clocks = CLOCK.findall(text.replace("24:00", "24:00"))
    if len(clocks) < 2:
        raise ComplianceConfigError(f"unreadable time window {text!r}")
    return _minutes(_clock(clocks[0]), allow_24=True), _minutes(_clock(clocks[1]), allow_24=True)


def _clock(text) -> time:
    if text == "24:00":
        return time(0, 0)
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def _minutes(value, allow_24=False) -> int:
    if allow_24 and value == time(0, 0):
        return 24 * 60
    return value.hour * 60 + value.minute


def _norm(text) -> str:
    return (text or "").replace("–", "-").replace("—", "-").lower()
