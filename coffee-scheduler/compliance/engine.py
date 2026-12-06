"""CS-013 / F10 labor-compliance engine.

The solver and the LLM call this. They do not compute legality themselves.
Unknown metrics, a missing tenant, and an incomplete proposal raise — they never
all-pass. US-FED rules always apply: the tenant jurisdiction string does not
list them, and dropping them would make minor-occupation rules invisible.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from data_access.session import execute_statement

from .equipment_catalog import EquipmentClassification, resolve_equipment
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
# Future verified profiles must supply supervision evidence. The seeded workbook still uses the
# legacy crew-headcount metric, whose supported vocabulary is pinned independently.
SUPERVISION_VOCABULARY = ("supervising_certified_staff_on_site", ">=", "HEADCOUNT")
EVALUABLE_VOCABULARY = SUPPORTED | {SUPERVISION_VOCABULARY}
CLOPEN_RULE_ID = "NYC-FWW-CLOPEN"
CHANGE_PREMIUM_RULE = "NYC-FWW-CHANGE-PREMIUM"
# Preserve statutory pay under a stale waivable_by_consent=TRUE row (§§20-1222, 20-1231).
NON_WAIVABLE_BY_CONSENT_RULES = frozenset({CLOPEN_RULE_ID, CHANGE_PREMIUM_RULE})
CHANGE_NOTICE_BUCKETS = frozenset({"<14d", "<7d", "<24h"})
CHANGE_IMPACTS = frozenset({"added", "no_impact", "reduced"})
CHANGE_CLOSURE_REASONS = frozenset({"safety", "utility", "transit", "disaster", "emergency"})
LAW_ID = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")
FLAG = re.compile(r"^([A-Za-z_]+)=(TRUE|FALSE)$", re.I)
CLOCK = re.compile(r"(\d{1,2}:\d{2})")
OVERNIGHT_MEAL_RULE = "NY-MEAL-EARLY-LATE-START"
NOON_MEAL_RULE = "NY-MEAL-NOON"
SCOPED_MEAL_RULES = frozenset({OVERNIGHT_MEAL_RULE, NOON_MEAL_RULE})
MAX_CONTINUOUS_WORK = timedelta(hours=6)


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
    # The store this span was worked at, when known. Only the spread-of-hours workday scope reads it
    # (to keep same-employer shifts and drop different-employer ones); overlap and weekly/minor rules
    # use every span regardless, so an untagged span (None) is unaffected by that scope.
    location_id: int | None = None
    # Schedule-only callers explicitly mark spans that do not establish attendance.
    worked: bool = True


@dataclass(frozen=True)
class ScheduleChangeEvent:
    """One change for the proposal's employee, containing only the affected shifts.

    Empty original or changed tuples represent an addition or cancellation. `posted_on`
    is the instant the change was communicated against the posted schedule.
    """

    original_shifts: tuple[ShiftSpan, ...]
    changed_shifts: tuple[ShiftSpan, ...]
    posted_on: datetime
    initiator: Literal["employer", "employee"]
    change_impact: Literal["added", "no_impact", "reduced"]
    employee_requested_in_writing: bool = False
    shift_trade: bool = False
    employer_closure_reason: Literal["safety", "utility", "transit", "disaster", "emergency"] | None = None
    triggers_overtime: bool = False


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
    # never needs, stores, or emits why the leave is protected, only that it is. Appended before
    # spread_locations so legacy positional Proposal callers (e.g. labor_compliance/service.py) cannot
    # shift into it.
    protected_leave: bool | None = None
    # The set of store ids under the SAME covered employer as this assignment on the workday, from the
    # explicit CS-021e employer/workday authority. When set, only spans at these stores count toward the
    # spread-of-hours span (a different employer's shift is excluded); None keeps the pre-authority
    # behavior of counting every span, so fixtures that never provision an authority are unchanged.
    # Kept LAST so it is keyword-only in practice for the positional callers above.
    spread_locations: frozenset[int] | None = None
    # The explicit employer/workday authority bounds (CS-021e migration 0048) governing THIS
    # assignment: the IANA zone and the civil-day boundary. When both are set the spread evaluator
    # resolves one authoritative workday [day_start, next day_start) for the assignment and uses it
    # for span membership, the rate date, dedup and the quote identity, instead of the civil calendar
    # date. Both None keeps the pre-authority civil-date behavior for legacy verification fixtures.
    workday_zone: str | None = None
    workday_day_start: time | None = None
    # CS-021c: the stable station identities the actual assignment covers, for duty/equipment
    # evaluation. None = not provided → the conservative role-title allow-list is used unchanged.
    # Appended LAST, after protected_leave, so positional callers cannot shift into it.
    assignment_stations: tuple[str, ...] | None = None
    schedule_change_event: ScheduleChangeEvent | None = None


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
    premium_amount_usd: Decimal | None = None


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


@dataclass(frozen=True)
class MealPeriodPolicy:
    """An approved store opt-in effective on the local shift start date."""

    tenant_id: str
    location_id: int
    effective_from: date

    def applies(self, proposal: Proposal, shift_day: date) -> bool:
        return (self.tenant_id == proposal.tenant_id and self.location_id == proposal.location_id
                and shift_day >= self.effective_from)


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
    meal_period_policy: MealPeriodPolicy | None = None
    employer_id: str | None = None
    # CS-021j: the tenant's approved, effective-dated equipment classifications, read only from
    # ``minor_equipment_classifications``. Defaults empty, so every device is UNKNOWN (denied) unless an
    # approved record is loaded from the database. Appended LAST.
    equipment_catalog: tuple[EquipmentClassification, ...] = ()
    # CS-021i: ``(shift_id, employee_id) -> reason`` for assignments whose station has a KNOWN canonical
    # duty source that could not be evaluated (refresh failed, or producer evidence not current). Set
    # only by the trusted lifecycle gate (api.duty_evidence), never from a request. The occupation rule
    # FAILs such an assignment instead of using the role-title fallback. Empty by default (a truly
    # absent source keeps the fallback). Appended LAST.
    unevaluated_duty: dict[tuple[str, int], str] = field(default_factory=dict)
    # CS-021i: ``(shift_id, employee_id)`` keys whose station has a KNOWN, current canonical duty source.
    # Set only by the trusted lifecycle gate. Such an assignment PASSes only on complete, consistent,
    # non-empty, fully permitted evidence; otherwise (incomplete, empty or conflicting) it FAILs and never
    # falls back to the role title. Empty by default. Appended LAST.
    known_duty_source: frozenset[tuple[str, int]] = frozenset()


@dataclass(frozen=True)
class WorkdayAuthority:
    """An approved, tenant-scoped statement of which employer owns a location and how its workday
    is bounded, read from ``employer_workday_authority`` (CS-021e migration 0048).

    It is the explicit source of truth the spread evaluator uses instead of guessing: ``employer_id``
    decides which adjacent stores combine into one workday (same employer) and which stay separate
    (different employers), ``zone`` is the governing IANA zone, and ``day_start`` is the civil-day
    boundary within that zone (00:00 for an ordinary midnight workday — stored, never assumed). The
    row's ``[effective_from, effective_to)`` window scopes it in time.
    """

    tenant_id: str
    employer_id: str
    location_id: int
    zone: str
    day_start: time
    effective_from: date
    effective_to: date | None

    def workday(self, employee_id: int, local_date: date) -> Workday:
        return Workday(self.tenant_id, self.employer_id, employee_id, local_date, self.zone, self.day_start)


@dataclass(frozen=True)
class Workday:
    """A tenant-scoped workday with stable identity and trustworthy bounds.

    NY hospitality spread-of-hours (12 NYCRR 146-1.6) owes one premium per employee per covered
    workday. The workday's identity — tenant, applicable employer, employee, and the LOCAL calendar
    date — is that entitlement's natural key, so a second evaluation of the same workday can
    recognise an existing obligation instead of re-quoting a full premium. Bounds are the half-open
    ``[day_start, next day_start)`` instants in ``zone`` (``day_start`` is the explicit civil-day
    boundary from the employer/workday authority, defaulting to midnight), derived from the zone so a
    DST-affected day is 23 or 25 real hours — never a guessed fixed instant or a store time zone,
    either of which can silently misplace a span and underpay.
    """

    tenant_id: str
    employer_id: str | None
    employee_id: int
    local_date: date
    zone: str
    day_start: time = time(0)

    def _zone(self) -> ZoneInfo:
        if not self.zone:
            raise ComplianceConfigError("workday requires a non-empty IANA zone")
        return ZoneInfo(self.zone)

    @property
    def start(self) -> datetime:
        return _zoned_boundary(self.local_date, self.day_start, self._zone()).astimezone(UTC)

    @property
    def end(self) -> datetime:
        return _zoned_boundary(self.local_date + timedelta(days=1), self.day_start, self._zone()).astimezone(UTC)

    def quote_key(self, premium_kind: str) -> tuple[str, str | None, int, str, str]:
        """Stable identity for a per-workday premium quote (binds policy/rate provenance callers)."""
        return (self.tenant_id, self.employer_id, self.employee_id, self.local_date.isoformat(), premium_kind)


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
    premium_identity: tuple | None = None
    pair_identity: tuple[str, str | None, int, str, str, str] | None = None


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


def _rule_effective_date(rule, shift_day: date, spread_date: date) -> date:
    """The date a rule's effective window is tested against: the authoritative workday date for the
    spread premium (it belongs to that workday), the civil shift day for every other rule (BUG-088)."""
    if vocab_key(rule.metric, rule.operator, rule.unit) == ("span_hours", "TRIGGER_WHEN_GT", "HOURS"):
        return spread_date
    return shift_day


def evaluate(proposal: Proposal, *, snapshot: Snapshot | None = None, persist: bool = False,
             clock: datetime | None = None, dsn: str | None = None, log: MemoryLog | None = None,
             conn=None, supervision: Supervision | None = None) -> Evaluation:
    if proposal.breaks is None:
        raise ComplianceConfigError("breaks is required; pass [] when no break is scheduled")
    _validate_proposal_times(proposal)
    if snapshot is None:
        snapshot = load_snapshot(proposal, dsn=dsn) if conn is None else load_scoped_snapshot(conn, proposal)
    _require_active_company_meal_rules(snapshot, proposal)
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
    # The spread premium belongs to its authoritative workday, which can be a different calendar date
    # than the civil shift day under a non-midnight boundary. Its effective-date window is therefore
    # checked against that workday date so a rule effective through the workday is not skipped because
    # the shift's civil date already crossed the boundary (BUG-088). Every other rule keeps civil
    # shift-day semantics.
    workday = authority_workday(proposal)
    spread_date = workday.local_date if workday is not None else shift_day
    applicable = []
    for rule in snapshot.rules:
        if not _in_force(rule, _rule_effective_date(rule, shift_day, spread_date)):
            continue
        if not _jurisdiction_ok(rule, snapshot.jurisdictions):
            continue
        if not _age_ok(rule, age):
            continue
        if rule.rule_id == CHANGE_PREMIUM_RULE and not _trigger_ok(rule, proposal):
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
    policy = snapshot.meal_period_policy
    scoped_meals = policy is not None and policy.applies(proposal, shift_day)
    results = []
    for rule in sorted(applicable, key=lambda item: (item.rule_id, item.effective_from)):
        if scoped_meals and rule.rule_id in SCOPED_MEAL_RULES:
            results.append(_company_meal(rule, proposal, zone))
            continue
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


def spread_entitlements(snapshot: Snapshot, proposal: Proposal, evaluation: Evaluation) -> list:
    """The typed, stable entitlement identity for each spread premium in THIS evaluation.

    Derived from the same snapshot, proposal and evaluation that priced the premium — never a second
    snapshot or a re-resolved authority — so the quote a claimant acknowledges cannot diverge from the
    pricing. Each identity binds the workday quote key (tenant, employer, employee, authoritative
    workday date, premium kind), the effective ``day_start`` boundary, the SCOPED ASSIGNMENT STATE
    (the member shifts' UTC intervals and stores — not merely the set of store ids), and the
    applicable authoritative rate VERSION — rule id, value, both effective bounds and jurisdiction,
    resolved from the pricing snapshot at the workday date. A same-amount change to the workday, the
    boundary, the scoped assignment intervals, or the applicable rate version (including a same
    id/value rule merely re-dated) therefore makes a prior acknowledgement stale.
    """
    spread = [row for row in evaluation.results
              if row.metric == "span_hours" and row.result == "PREMIUM"]
    if not spread:
        return []
    zone = ZoneInfo(snapshot.timezone)
    workday = authority_workday(proposal)
    shift_day = proposal.start_at.astimezone(zone).date()
    workday_date = workday.local_date if workday is not None else shift_day
    own, *others = _shifts(proposal)
    scoped = [span for span in others
              if proposal.spread_locations is None or span.location_id in proposal.spread_locations]
    members = _workday_member_spans([own, *scoped], zone, shift_day, workday)
    member_state = sorted(
        [_utc(span.start).isoformat(), _utc(span.end).isoformat(), span.location_id] for span in members
    )
    boundary = proposal.workday_day_start.isoformat() if proposal.workday_day_start is not None else None
    # Bind the actual applicable authoritative rate VERSION from the pricing snapshot at the workday
    # date, with effective bounds and jurisdiction, so re-dating a rule of the same id and value (which
    # keeps the premium amount) still changes the acknowledged evidence (remaining BUG-086 AC).
    rate_rows = sorted(
        [rule.rule_id, str(rule.value_num), rule.effective_from.isoformat(),
         rule.effective_to.isoformat() if rule.effective_to is not None else None, rule.jurisdiction]
        for rule in snapshot.rules
        if vocab_key(rule.metric, rule.operator, rule.unit) == ("rate", ">=", "USD")
        and rule.value_num is not None
        and _jurisdiction_ok(rule, snapshot.jurisdictions)
        and _in_force(rule, workday_date)
        and rule.verification_status == "VERIFIED"
    )
    if workday is None:
        workday = Workday(snapshot.tenant_id, proposal.employer_id, proposal.employee_id,
                          shift_day, snapshot.timezone)
    return [
        [list(workday.quote_key(row.rule_id)), boundary, member_state, rate_rows]
        for row in spread
    ]


def _prior_workday_premium(
    snapshot: Snapshot, proposal: Proposal, evaluation: Evaluation, proposed: ShiftSpan, prior: list[ShiftSpan],
) -> Decimal:
    span_key = ("span_hours", "TRIGGER_WHEN_GT", "HOURS")
    policy = tuple(rule for rule in snapshot.rules
                   if vocab_key(rule.metric, rule.operator, rule.unit) == span_key
                   and _jurisdiction_ok(rule, snapshot.jurisdictions))
    zone = ZoneInfo(snapshot.timezone)
    wd = authority_workday(proposal)
    day = wd.local_date if wd is not None else proposed.start.astimezone(zone).date()
    if wd is None:
        # Civil-date anchoring (legacy): a span across calendar dates can affect multiple workdays.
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

    # The prior obligation for THIS workday counts only same-employer shifts that fall inside the
    # authoritative workday window (or, legacy, the civil date); a different employer's shift or a
    # shift in an adjacent workday is not part of this workday, and a boundary-crossing shift fails
    # closed in _workday_member_spans.
    scoped_prior = [
        span for span in prior
        if proposal.spread_locations is None or span.location_id in proposal.spread_locations
    ]
    workday = _workday_member_spans(scoped_prior, zone, day, wd)
    ordered = sorted([proposed, *workday], key=lambda span: _utc(span.start))
    if wd is None:
        # F10 anchors policy to the shift's start date; every member must sit on that civil date.
        if any(span.start.astimezone(zone).date() != day or span.end.astimezone(zone).date() != day
               for span in ordered):
            raise ComplianceUnavailable("The workday premium cannot be reconciled across multiple workdays.")
    else:
        # The proposed assignment itself must sit wholly within the configured workday window.
        lo, hi = _utc(wd.start), _utc(wd.end)
        if _utc(proposed.start) < lo or _utc(proposed.end) > hi:
            raise ComplianceUnavailable("the assignment crosses the configured workday boundary")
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


def load_workday_authority(conn, tenant_id: str, location_id: int, day: date) -> WorkdayAuthority:
    """Read the approved employer/workday authority governing a location on a workday.

    Tenant isolation is enforced by RLS on ``employer_workday_authority`` (the caller holds the
    scoped transaction), so the authority can never be selected by an untrusted request field — the
    reason this replaces ``Proposal.employer_id`` as the authority. The migration's exclusion
    constraint already forbids two employers owning one location on one day; the length check is
    defence-in-depth so an unexpected overlap fails closed rather than silently picking one. A
    location with no governing row fails closed: the spread workday cannot be priced without it.
    """
    rows = conn.execute(
        """SELECT employer_id, zone, day_start, effective_from, effective_to
           FROM employer_workday_authority
           WHERE location_id = %s AND effective_from <= %s
             AND (effective_to IS NULL OR effective_to > %s)""",
        (location_id, day, day),
    ).fetchall()
    if not rows:
        raise ComplianceUnavailable(f"no employer workday authority for location {location_id} on {day}")
    if len(rows) != 1:
        raise ComplianceUnavailable(f"ambiguous employer workday authority for location {location_id} on {day}")
    employer_id, zone, day_start, eff_from, eff_to = rows[0]
    return WorkdayAuthority(str(tenant_id), employer_id, location_id, zone, day_start, eff_from, eff_to)


def same_employer_locations(conn, employer_id: str, day: date) -> frozenset[int]:
    """The set of locations the given employer owns on a workday, under the caller's RLS scope.

    Shifts at these locations (and only these) combine into one covered workday for the spread
    premium; a location owned by a different employer on that day is excluded.
    """
    rows = conn.execute(
        """SELECT location_id FROM employer_workday_authority
           WHERE employer_id = %s AND effective_from <= %s
             AND (effective_to IS NULL OR effective_to > %s)""",
        (employer_id, day, day),
    ).fetchall()
    return frozenset(row[0] for row in rows)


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
                  waiver_doc_required, priority, effective_from, effective_to, verification_status,
                  premium_amount_usd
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
    parts = tuple(part for part in str(tenant[1]).split("+") if part)
    # Record the basic-minimum floor scoped to the covered jurisdiction and the proposal's workday
    # date (anchored to the span start, consistent with F10 policy anchoring), not the unscoped max
    # of every rate row (the documented NY-SPREAD-10H blocker). This is best-effort provenance: the
    # spread handler resolves the floor authoritatively and fails closed there, so loading a
    # snapshot for an unrelated evaluation on a date with no in-force or an ambiguous floor must not
    # raise. A None here never silently underpays — the handler still refuses to price without one.
    workday_date = proposal.start_at.astimezone(ZoneInfo(tenant[0])).date()
    try:
        wage_floor = resolve_basic_minimum(rules, parts, workday_date)
    except ComplianceUnavailable:
        wage_floor = None
    policy_row = execute_statement(
        conn,
        """SELECT effective_from FROM public.store_meal_period_policies
           WHERE tenant_id = %s AND location_id = %s""",
        (proposal.tenant_id, proposal.location_id),
    ).fetchone()
    policy = None if policy_row is None else MealPeriodPolicy(
        str(proposal.tenant_id), proposal.location_id, policy_row[0],
    )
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
        wage_floor=wage_floor,
        station_duties=_read_station_duties(conn, proposal),
        station_location=_read_station_locations(conn),
        meal_period_policy=policy,
        employer_id=employers[0][0],
        equipment_catalog=_read_equipment_catalog(conn),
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


def _read_equipment_catalog(conn) -> tuple[EquipmentClassification, ...]:
    """Load the tenant's approved equipment classifications in one RLS-scoped query (CS-021j).

    Every version is read, not just the current one, so a historical shift resolves against the
    record in force on its own date. The table is written only by ``equipment_catalog_ops``; no
    request or proposal field reaches this reader, so a classification cannot be injected. One query
    per snapshot, which the solver and publish gate cache per employee — no per-candidate N+1.
    """
    return tuple(
        EquipmentClassification(
            tenant_id=str(row[0]), classification_id=str(row[1]), equipment_key=row[2],
            operation_code=row[3], classification=row[4], cfr_citation=row[5], source_url=row[6],
            approval_reference=row[7], approved_on=row[8], effective_from=row[9], effective_to=row[10],
        )
        for row in conn.execute(
            """SELECT tenant_id, classification_id, equipment_key, operation_code, classification,
                      cfr_citation, source_url, approval_reference, approved_on, effective_from,
                      effective_to
               FROM minor_equipment_classifications
               ORDER BY equipment_key, effective_from"""
        ).fetchall()
    )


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
        premium_amount_usd=None if row[21] is None else Decimal(row[21]),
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
    if _utc(end) <= _utc(start):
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
        return _schedule_change_premium(rule, snapshot, proposal)
    if key == ("rest_hours_between_shifts", ">=", "HOURS"):
        if rule.rule_id == CLOPEN_RULE_ID:
            return _clopening(rule, snapshot, proposal, zone)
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
        # One authoritative workday per assignment (from the employer/workday authority bounds) drives
        # membership, the rate date and the quote identity; without authority the civil date is used.
        workday = authority_workday(proposal)
        workday_date = workday.local_date if workday is not None else shift_day
        observed = _span_hours(proposal, zone, shift_day, workday)
        if observed <= rule.value_num:
            return _result(rule, "PASS", None, f"{rule.rule_id} span {observed}h <= {rule.value_num}", None, rule.value_num)
        # Resolve the basic minimum scoped to this workday's date and covered jurisdiction, failing
        # closed on ambiguity/absence, rather than the snapshot's unscoped max. A snapshot built
        # without any rate-floor rule (pre-resolved fixtures) falls back to its wage_floor.
        floor = resolve_basic_minimum(snapshot.rules, snapshot.jurisdictions, workday_date)
        if floor is None:
            floor = snapshot.wage_floor
        if floor is None:
            raise ComplianceConfigError(f"{rule.rule_id} spread premium needs a rate >= wage-floor rule")
        if workday is None:
            workday = Workday(snapshot.tenant_id, proposal.employer_id, proposal.employee_id, workday_date, snapshot.timezone)
        return _result(
            rule, "PREMIUM", _money(floor),
            f"{rule.rule_id} spread {observed}h adds 1h at basic minimum wage; workday={workday.quote_key(rule.rule_id)}",
            None, rule.value_num,
        )
    raise ComplianceConfigError(f"no handler for {key}")


def _require_active_company_meal_rules(snapshot: Snapshot, proposal: Proposal) -> None:
    policy = snapshot.meal_period_policy
    if policy is None or not snapshot.timezone:
        return
    shift_day = proposal.start_at.astimezone(ZoneInfo(snapshot.timezone)).date()
    if not policy.applies(proposal, shift_day):
        return
    active = [
        rule.rule_id for rule in snapshot.rules if rule.rule_id in SCOPED_MEAL_RULES
        and _in_force(rule, shift_day) and _jurisdiction_ok(rule, snapshot.jurisdictions)
    ]
    if len(active) != len(SCOPED_MEAL_RULES) or set(active) != SCOPED_MEAL_RULES:
        raise ComplianceUnavailable("Company meal policy requires one active version of each meal rule.")


def _company_meal(rule: Rule, proposal: Proposal, zone: ZoneInfo) -> RuleResult:
    overnight = rule.rule_id == OVERNIGHT_MEAL_RULE
    minimum = 45 if overnight else 30
    if (vocab_key(rule.metric, rule.operator, rule.unit) != ("break_minutes", ">=", "MINUTES")
            or rule.enforcement != "HARD" or rule.value_num != minimum):
        raise ComplianceConfigError("The approved company meal policy requires the standard meal rule.")
    start, end = _utc(proposal.start_at), _utc(proposal.end_at)
    local_start = start.astimezone(zone)
    afternoon = local_start.time() >= time(13)
    applies = end - start > MAX_CONTINUOUS_WORK
    if overnight:
        applies = applies and (afternoon or local_start.time() < time(6))
        ok = not applies or _company_overnight_meal(proposal.breaks, start, end, minimum)
    else:
        noon_start = _utc(datetime.combine(local_start.date(), time(11), zone))
        noon_end = _utc(datetime.combine(local_start.date(), time(14), zone))
        applies = applies and not afternoon and start < noon_end and end > noon_start
        ok = not applies or any(
            max(noon_start, start) <= _utc(meal.start)
            and _utc(meal.end) <= min(noon_end, end)
            and _utc(meal.end) - _utc(meal.start) >= timedelta(minutes=minimum)
            for meal in proposal.breaks
        )
    detail = ("company meal placement and work interval requirement"
              if overnight else "company noon meal within the shift and noon window")
    reason = f"{rule.rule_id} {detail}" if applies else f"{rule.rule_id} company meal condition not met"
    outcome = _result(rule, "PASS" if ok else "FAIL", None, reason, None, rule.value_num)
    return replace(outcome, verification_status="ASSUMPTION")


def _company_overnight_meal(breaks: list[Break], start: datetime, end: datetime, minimum: int) -> bool:
    elapsed = end - start
    complete_meals = sorted(
        (lo, hi) for lo, hi in ((_utc(meal.start), _utc(meal.end)) for meal in breaks)
        if start <= lo and hi <= end and hi - lo >= timedelta(minutes=minimum)
    )
    # Double both sides instead of rounding a half-microsecond midpoint.
    if not any(abs(2 * (lo - start) - elapsed) <= timedelta(hours=2) for lo, _ in complete_meals):
        return False
    cursor = start
    for lo, hi in complete_meals:
        if lo - cursor > MAX_CONTINUOUS_WORK:
            return False
        cursor = max(cursor, hi)
    return end - cursor <= MAX_CONTINUOUS_WORK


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

# CS-021c operation vocabulary. OPERATIONS (what the minor does) and devices (the machine) are
# SEPARATE typed vocabularies (BUG-095): a duty's `duty_code` is looked up only in OPERATIONS and its
# `device_class` only in the approved CS-021j equipment catalog, so a device identifier in the
# operation field authorizes nothing and vice versa. An operation flagged `requires_device` is a
# machine task that is lawful only with a device whose approved, in-force catalog record is PERMITTED
# for that same operation. The former synthetic in-code device map is gone (CS-021j): with no approved
# record, every device is UNKNOWN and denies. The rule stays VERIFY (docs/sdd-cs021c.md, sdd-cs021j.md).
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


def classify_duty(duty: DutyFact, catalog=(), on: date | None = None) -> tuple[str, str | None]:
    """Classify one duty as PERMITTED / RESTRICTED / UNKNOWN with its source citation.

    The operation (`duty_code`) is validated against OPERATIONS and the device (`device_class`) only
    through the approved equipment ``catalog`` in force ``on`` the shift date — never interchangeably
    (BUG-095, CS-021j). A restricted operation denies outright. A permitted equipment operation
    requires a device whose single in-force record is PERMITTED for that operation: a missing,
    unknown, unapproved, expired, conflicting, malformed, restricted or incompatible device is not
    permitted and is never rescued by the operation. A permitted non-equipment operation must carry NO
    device (a device there is an incompatible field).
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
    resolution = resolve_equipment(catalog, duty.device_class, on)
    if resolution.record is None:
        return "UNKNOWN", None  # unknown/unapproved device, or an unusable catalog entry for it
    device = resolution.record
    if device.classification != "PERMITTED":
        return device.classification, device.cfr_citation
    if device.operation_code != duty.duty_code:
        return "UNKNOWN", None  # device approved for a different operation
    return "PERMITTED", op_citation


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
    # CS-021i: a KNOWN canonical duty source that could not be evaluated for this assignment is not
    # "absent evidence": its duties exist but are unjudged, so the role title must not stand in for them.
    unevaluated = snapshot.unevaluated_duty.get((str(proposal.shift_id), proposal.employee_id))
    if unevaluated is not None:
        return _result(
            rule, "FAIL", None,
            f"{rule.rule_id} canonical duty evidence for this assignment could not be evaluated "
            f"({unevaluated}); a known duty source never falls back to the role title", None)
    per_station = {station: _active_evidence(snapshot, proposal, station, shift_day)
                   for station in proposal.assignment_stations}
    for rows in per_station.values():
        for evidence in rows:
            for duty in evidence.duties:
                verdict, citation = classify_duty(duty, snapshot.equipment_catalog, shift_day)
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
    # CS-021i: a KNOWN canonical source that does not establish every duty (incomplete, empty or
    # conflicting evidence) is not absent evidence: the role title must not stand in for it.
    if (str(proposal.shift_id), proposal.employee_id) in snapshot.known_duty_source:
        return _result(rule, "FAIL", None,
                       f"{rule.rule_id} the known canonical duty source for this assignment is incomplete, "
                       f"empty or conflicting; a known duty source never falls back to the role title", None)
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


def _result(rule, result, cost, reason, waived, bound=None, *, premium_identity=None) -> RuleResult:
    if result not in RESULTS:
        raise ComplianceConfigError(result)
    return RuleResult(
        rule.rule_id, result, cost, reason, rule.verification_status, waived,
        rule.metric, rule.priority, rule.enforcement, bound, premium_identity,
    )


def _unique_tier_entries(pairs: list[tuple[str, object]]) -> dict[str, object]:
    entries = dict(pairs)
    if len(entries) != len(pairs):
        raise ValueError("duplicate tier key")
    return entries


def _change_tiers(rule: Rule) -> dict[str, dict[str, int]]:
    """Read the Labor_Rules.value_text JSON object of whole USD amounts."""
    error = f"{rule.rule_id} premium tiers are prose or invalid; refusing to invent an amount"
    if rule.rule_id != CHANGE_PREMIUM_RULE or rule.value_num is not None:
        raise ComplianceConfigError(error)
    try:
        matrix = json.loads(rule.value_text, object_pairs_hook=_unique_tier_entries)
    except (ValueError, TypeError, RecursionError):
        raise ComplianceConfigError(error) from None
    if not isinstance(matrix, dict) or matrix.keys() != CHANGE_NOTICE_BUCKETS:
        raise ComplianceConfigError(error)
    for tier in matrix.values():
        if not isinstance(tier, dict) or tier.keys() != CHANGE_IMPACTS:
            raise ComplianceConfigError(error)
        if any(type(amount) is not int or amount <= 0 for amount in tier.values()):
            raise ComplianceConfigError(error)
    return matrix


def _change_shift_version(spans: tuple[ShiftSpan, ...]) -> tuple:
    if not isinstance(spans, tuple):
        raise ComplianceConfigError("schedule change requires original and changed shift tuples")
    version = []
    for span in spans:
        if not isinstance(span, ShiftSpan) or not all(isinstance(dt, datetime) for dt in (span.start, span.end)):
            raise ComplianceConfigError("schedule change requires valid shift spans")
        _validate_span_times(span.start, span.end, "schedule change shift")
        version.append((_utc(span.start).isoformat(), _utc(span.end).isoformat(),
                        str(span.location_id or ""), str(span.shift_id or "")))
    return tuple(sorted(version))


def _schedule_change_premium(rule: Rule, snapshot: Snapshot, proposal: Proposal) -> RuleResult:
    if rule.rule_id != CHANGE_PREMIUM_RULE:
        raise ComplianceConfigError(f"{rule.rule_id} premium tiers are prose; refusing to invent an amount")
    event = proposal.schedule_change_event
    if not isinstance(event, ScheduleChangeEvent):
        raise ComplianceConfigError(f"{rule.rule_id} requires a schedule change record")
    if (
        event.initiator not in ("employer", "employee")
        or any(type(value) is not bool for value in (
            event.employee_requested_in_writing, event.shift_trade, event.triggers_overtime,
        ))
        or (event.employer_closure_reason is not None
            and (not isinstance(event.employer_closure_reason, str)
                 or event.employer_closure_reason not in CHANGE_CLOSURE_REASONS))
    ):
        raise ComplianceConfigError(f"{rule.rule_id} has invalid initiator or carve-out evidence")
    if (
        event.initiator == "employee" or event.employee_requested_in_writing or event.shift_trade
        or event.employer_closure_reason is not None or event.triggers_overtime
    ):
        return _result(rule, "PASS", None, f"{rule.rule_id} exempt schedule change", None)
    if not isinstance(event.posted_on, datetime) or event.posted_on.utcoffset() is None:
        raise ComplianceConfigError(f"{rule.rule_id} requires timezone-aware posted_on")
    if not isinstance(event.change_impact, str) or event.change_impact not in CHANGE_IMPACTS:
        raise ComplianceConfigError(f"{rule.rule_id} requires a valid change impact")
    if (str(proposal.tenant_id) != str(snapshot.tenant_id) or proposal.employee_id != snapshot.employee.employee_id
            or not proposal.employer_id):
        raise ComplianceConfigError(f"{rule.rule_id} requires a scoped tenant, employer and employee")
    original = _change_shift_version(event.original_shifts)
    changed = _change_shift_version(event.changed_shifts)
    if not original and not changed:
        raise ComplianceConfigError(f"{rule.rule_id} change record has no affected shifts")
    if original == changed:
        return _result(rule, "PASS", None, f"{rule.rule_id} shift versions are identical", None)
    posted_on = _utc(event.posted_on)
    # A moved or canceled shift keeps its original start in the notice calculation.
    first_start = min(_utc(span.start) for span in event.original_shifts + event.changed_shifts)
    notice = first_start - posted_on
    if notice >= timedelta(days=14):
        return _result(rule, "PASS", None, f"{rule.rule_id} at least 14 days' notice", None)
    # The plan assigns exact 24-hour and seven-day notice to the costlier tier.
    if notice <= timedelta(hours=24):
        bucket = "<24h"
    elif notice <= timedelta(days=7):
        bucket = "<7d"
    else:
        bucket = "<14d"
    amount = Decimal(_change_tiers(rule)[bucket][event.change_impact])
    identity = (
        str(proposal.tenant_id), proposal.employer_id, proposal.employee_id,
        (original, changed), posted_on.isoformat(), event.change_impact,
    )
    return _result(
        rule, "PREMIUM", amount, f"{rule.rule_id} {bucket} notice, {event.change_impact} hours",
        None, premium_identity=identity,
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
        return proposal.schedule_change or (
            rule.rule_id == CHANGE_PREMIUM_RULE and proposal.schedule_change_event is not None
        )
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
    if rule.rule_id == CHANGE_PREMIUM_RULE:
        if spec and spec.upper() != "FWW_COVERED=TRUE":
            raise ComplianceConfigError(f"{rule.rule_id} requires the fww_covered=TRUE employer flag")
        spec = "fww_covered=TRUE"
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


def resolve_basic_minimum(rules, jurisdictions, day: date) -> Decimal | None:
    """Resolve the effective basic minimum wage for a covered workday.

    12 NYCRR 146-1.6 prices the spread premium at the *basic minimum wage* — the statutory floor
    for the covered jurisdiction in force on the workday — not the employee's own (often higher)
    rate and not the unscoped maximum of every ``rate>=`` row across regions and dates. Resolution
    is scoped by jurisdiction (``_jurisdiction_ok``) and workday date (``_in_force``) and restricted
    to VERIFIED floors. Precedence is uniqueness: exactly one applicable floor value resolves; zero
    or more than one fails closed rather than guessing a cross-jurisdiction ranking or defaulting to
    zero. Returns ``None`` only when the snapshot carries no ``rate>=`` floor rule at all, so a
    caller holding a pre-resolved floor can fall back without masking the absent-floor case.
    """
    floors = [
        rule for rule in rules
        if vocab_key(rule.metric, rule.operator, rule.unit) == ("rate", ">=", "USD")
        and rule.value_num is not None
    ]
    if not floors:
        return None
    values = {
        rule.value_num for rule in floors
        if _jurisdiction_ok(rule, jurisdictions)
        and _in_force(rule, day)
        and rule.verification_status == "VERIFIED"
    }
    if not values:
        raise ComplianceUnavailable(
            "no verified basic-minimum rate rule is in force for the covered workday"
        )
    if len(values) > 1:
        raise ComplianceUnavailable(
            "overlapping basic-minimum rate rules resolve to more than one value for the covered workday"
        )
    return next(iter(values))


def _zoned_boundary(local_date: date, day_start: time, zone: ZoneInfo) -> datetime:
    """The aware instant of ``day_start`` on ``local_date`` in ``zone``, failing closed when that wall
    time is not a single real instant.

    A workday boundary that lands inside a DST spring-forward gap does not exist, and one inside a
    fall-back repeat is ambiguous (two instants); either would silently misplace the whole workday, so
    rather than let zoneinfo pick a fold we reject it with an explicit compliance outcome (BUG-086).
    """
    naive = datetime.combine(local_date, day_start)
    early = naive.replace(tzinfo=zone, fold=0)
    late = naive.replace(tzinfo=zone, fold=1)
    if early.utcoffset() != late.utcoffset():
        raise ComplianceUnavailable("the configured workday boundary is ambiguous on a DST transition")
    if early.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive:
        raise ComplianceUnavailable("the configured workday boundary does not exist on a DST transition")
    return early


def authority_workday(proposal: Proposal) -> Workday | None:
    """The single authoritative workday for the proposed assignment, from the employer/workday
    authority bounds carried on the proposal.

    The workday is the one civil-boundary interval [day_start, next day_start) in the configured zone
    that CONTAINS the assignment's start instant — so a 03:00 start under an 04:00 boundary resolves
    to the PREVIOUS calendar date's workday, not the civil date. Returns None when no authority
    governs the assignment, so the legacy civil-date path is used and existing fixtures are unchanged.
    """
    if proposal.workday_zone is None or proposal.workday_day_start is None:
        return None
    zone = ZoneInfo(proposal.workday_zone)
    local_date = proposal.start_at.astimezone(zone).date()
    boundary = _zoned_boundary(local_date, proposal.workday_day_start, zone)
    if _utc(proposal.start_at) < _utc(boundary):
        local_date = local_date - timedelta(days=1)
    workday = Workday(proposal.tenant_id, proposal.employer_id, proposal.employee_id, local_date,
                      proposal.workday_zone, proposal.workday_day_start)
    # Validate both bounds now so an ambiguous/nonexistent boundary fails here, not mid-pricing.
    _ = workday.start, workday.end
    return workday


def _workday_member_spans(spans, zone, day, workday):
    """The spans that belong to the covered workday (callers pre-apply same-employer scoping).

    With an authoritative ``workday``, a span is a member only when it lies entirely inside
    [workday.start, workday.end); a span that overlaps the window but crosses a boundary is
    legally/operationally ambiguous for a single-workday premium, so it fails closed rather than being
    split or mis-assigned (BUG-086). Without authority, membership is the legacy civil-date test, so
    existing fixtures are unchanged.
    """
    if workday is None:
        return [span for span in spans if _spans_day(span, zone, day)]
    lo, hi = _utc(workday.start), _utc(workday.end)
    members = []
    for span in spans:
        s0, s1 = _utc(span.start), _utc(span.end)
        if s1 <= lo or s0 >= hi:
            continue  # entirely outside this workday — a different workday's shift
        if s0 < lo or s1 > hi:
            raise ComplianceUnavailable("a shift crosses the configured workday boundary")
        members.append(span)
    return members


def _span_hours(proposal, zone, day, workday: Workday | None = None) -> Decimal:
    own, *others = _shifts(proposal)
    # `own` is always the target assignment; other stores count only under the same-employer scope.
    # Membership and span bounds come from the authoritative workday interval when present (not the
    # civil date), so an 00:00-03:00 shift in the prior workday is not combined with an 08:00-12:00
    # shift (BUG-086).
    scoped = [span for span in others if proposal.spread_locations is None or span.location_id in proposal.spread_locations]
    members = _workday_member_spans([own, *scoped], zone, day, workday)
    overlapping = [(_utc(span.start), _utc(span.end)) for span in members]
    if not overlapping:
        return Decimal(0)
    earliest = min(item[0] for item in overlapping)
    latest = max(item[1] for item in overlapping)
    return _elapsed_hours(earliest, latest)


def _previous_shift(proposal: Proposal, *, worked_only: bool = False) -> ShiftSpan | None:
    start = _utc(proposal.start_at)
    prior = (
        span for span in proposal.week_shifts or []
        if (not worked_only or span.worked is True) and _utc(span.end) <= start
    )
    return max(prior, key=lambda span: (_utc(span.end), _utc(span.start)), default=None)


def _rest_gap(proposal, zone, *, prior: ShiftSpan | None = None) -> Decimal:
    if prior is None:
        prior = _previous_shift(proposal)
    if prior is None:
        return Decimal(24)
    return _elapsed_hours(prior.end, proposal.start_at.astimezone(zone))


def _clopening(rule: Rule, snapshot: Snapshot, proposal: Proposal, zone: ZoneInfo) -> RuleResult:
    if proposal.spread_locations is not None:
        proposal = replace(proposal, week_shifts=[
            span for span in proposal.week_shifts or []
            if span.location_id in (None, proposal.location_id) or span.location_id in proposal.spread_locations
        ])
    open_start, open_end = _utc(proposal.start_at), _utc(proposal.end_at)
    opening_worked = any(
        span.worked is True and (span.location_id is None or span.location_id == proposal.location_id)
        and (span.shift_id is None or proposal.shift_id is None or span.shift_id == proposal.shift_id)
        and _utc(span.start) == open_start and _utc(span.end) == open_end
        for span in proposal.week_shifts or []
    )
    worked_close = _previous_shift(proposal, worked_only=True) if opening_worked else None
    prior = worked_close or _previous_shift(proposal)
    threshold = rule.value_num
    if prior is None:
        return _result(rule, "PASS", None, f"{rule.rule_id} no preceding shift", None, threshold)
    gap = _rest_gap(proposal, zone, prior=prior)
    if gap >= threshold:
        return _result(rule, "PASS", None, f"{rule.rule_id} rest {gap}h >= {threshold}", None, threshold)
    close_day = prior.start.astimezone(zone).date()
    open_day = proposal.start_at.astimezone(zone).date()
    if open_day != close_day + timedelta(days=1):
        return _result(rule, "PASS", None, f"{rule.rule_id} shifts do not start on consecutive days", None, threshold)
    if worked_close is None:
        reason = f"{rule.rule_id} clopening rest {gap}h < {threshold} without worked-pair evidence"
        return _result(rule, "FAIL", None, reason, None, threshold)
    amount = rule.premium_amount_usd
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0:
        raise ComplianceConfigError(f"{rule.rule_id} requires a finite positive premium_amount_usd")
    close_workday = Workday(
        snapshot.tenant_id, snapshot.employer_id or proposal.employer_id,
        proposal.employee_id, close_day, zone.key,
    )
    *scope_and_close_day, _ = close_workday.quote_key(rule.rule_id)
    identity = (*scope_and_close_day, open_day.isoformat(), rule.rule_id)
    reason = f"{rule.rule_id} clopening pair with rest {gap}h < {threshold}; pair={identity!r}"
    return replace(_result(rule, "PREMIUM", amount, reason, None, threshold), pair_identity=identity)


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
