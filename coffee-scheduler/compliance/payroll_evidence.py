"""Calculate staged payroll obligations from complete trusted evidence.

Production adapters own source approval, version checks, persistence and export.
"""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZERO = Decimal(0)
HOUR = Decimal(3600)


class PayrollEvidenceError(ValueError):
    """The supplied event is incomplete or needs payroll review."""


@dataclass(frozen=True)
class PremiumScope:
    tenant_id: UUID
    employee_id: int

    def __post_init__(self):
        if not isinstance(self.tenant_id, UUID) or type(self.employee_id) is not int:
            raise PayrollEvidenceError("Tenant and employee identity are required.")


@dataclass(frozen=True)
class ShiftInterval:
    start: datetime
    end: datetime

    def __post_init__(self):
        if _instant(self.end) <= _instant(self.start):
            raise PayrollEvidenceError("Shift end must follow its start.")

    @property
    def duration(self) -> timedelta:
        return _instant(self.end) - _instant(self.start)


@dataclass(frozen=True)
class AttendanceSegment:
    interval: ShiftInterval
    hourly_rate: Decimal


@dataclass(frozen=True)
class CallInEvidence:
    scope: PremiumScope
    report_id: UUID
    covered: bool | None
    authorized_report: bool | None
    scheduled_seconds: tuple[int, ...]
    regularly_scheduled: bool | None
    attendance: tuple[AttendanceSegment, ...] | None
    basic_rate: Decimal | None


class ChangeException(Enum):
    NONE = "none"
    EMPLOYEE_REQUEST = "documented_employee_request"
    VOLUNTARY_TRADE = "documented_voluntary_trade"
    EXIGENT_CLOSURE = "documented_exigent_closure"
    REQUIRED_OVERTIME = "documented_required_overtime"
    FULL_WAGES_PAID = "documented_full_wages_paid"


@dataclass(frozen=True)
class ScheduleChangeEvidence:
    scope: PremiumScope
    change_id: UUID
    covered: bool | None
    schedule_start: datetime
    notified_at: datetime
    before: ShiftInterval | None
    after: ShiftInterval | None
    exception: ChangeException | None
    consent: bool | None
    exception_record_id: UUID | None = None
    paid_amount: Decimal = ZERO
    payment_record_id: UUID | None = None


@dataclass(frozen=True)
class ClopeningEvidence:
    scope: PremiumScope
    covered: bool | None
    timezone: str
    first_shift_id: UUID
    second_shift_id: UUID
    first_worked: ShiftInterval | None
    second_worked: ShiftInterval | None
    attendance_confirmed: bool | None
    consent: bool | None


@dataclass(frozen=True)
class CalculatedPremium:
    obligation_id: UUID
    rule_id: str
    amount: Decimal
    outstanding: Decimal
    attendance_wages: Decimal = ZERO


def _instant(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PayrollEvidenceError("An absolute timestamp is required.")
    return value.astimezone(UTC)


def _seconds(duration: timedelta) -> Decimal:
    return Decimal(duration.days * 86400 + duration.seconds) + Decimal(duration.microseconds).scaleb(-6)


def _confirmed(value: bool | None) -> bool:
    if type(value) is not bool:
        raise PayrollEvidenceError("A confirmed applicability fact is required.")
    return value


def _money(value: Decimal | None, *, positive: bool = False) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < ZERO or (positive and value == ZERO):
        raise PayrollEvidenceError("A valid money amount is required.")
    return value


def _premium(scope, rule_id, event_ids, amount, *, paid=ZERO, wages=ZERO):
    if any(not isinstance(identity, UUID) for identity in event_ids):
        raise PayrollEvidenceError("Canonical event identity is required.")
    key = ":".join(map(str, (scope.tenant_id, scope.employee_id, rule_id, *event_ids)))
    return CalculatedPremium(uuid5(NAMESPACE_URL, "coffeeshop-scheduler:payroll:" + key),
                             rule_id, amount, max(ZERO, amount - paid), wages)


def call_in_premium(evidence: CallInEvidence) -> CalculatedPremium | None:
    if not _confirmed(evidence.covered) or not _confirmed(evidence.authorized_report):
        return None
    fixed = _confirmed(evidence.regularly_scheduled)
    spans = evidence.scheduled_seconds
    if len(spans) not in (1, 2, 3) or any(type(value) is not int or value <= 0 for value in spans):
        raise PayrollEvidenceError("Valid shift-count and duration evidence is required.")
    floor_seconds = (3, 6, 8)[len(spans) - 1] * 3600
    if len(spans) > 1 and sum(spans) > floor_seconds:
        raise PayrollEvidenceError("This multi-shift combination requires payroll review.")
    guarantee = min(sum(spans), floor_seconds) if fixed else floor_seconds
    basic_rate = _money(evidence.basic_rate, positive=True)
    if evidence.attendance is None:
        raise PayrollEvidenceError("Complete attendance evidence is required.")
    actual_seconds, wages, previous_end = ZERO, ZERO, None
    for segment in sorted(evidence.attendance, key=lambda row: _instant(row.interval.start)):
        if previous_end is not None and _instant(segment.interval.start) < previous_end:
            raise PayrollEvidenceError("Overlapping attendance requires payroll review.")
        previous_end = _instant(segment.interval.end)
        seconds = _seconds(segment.interval.duration)
        actual_seconds += seconds
        wages += seconds * _money(segment.hourly_rate, positive=True) / HOUR
    balance = max(ZERO, Decimal(guarantee) - actual_seconds) * basic_rate / HOUR
    return _premium(evidence.scope, "NY-CALLIN-HOSP", (evidence.report_id,), balance, wages=wages)


def _change_is_material(before: ShiftInterval | None, after: ShiftInterval | None) -> bool:
    if before is None or after is None:
        if before is after:
            raise PayrollEvidenceError("A schedule-change event must identify at least one version.")
        return True
    threshold = timedelta(minutes=15)
    return (abs(_instant(before.start) - _instant(after.start)) > threshold
            or abs(_instant(before.end) - _instant(after.end)) > threshold)


def schedule_change_premium(evidence: ScheduleChangeEvidence) -> CalculatedPremium | None:
    if not _confirmed(evidence.covered):
        return None
    notice = _instant(evidence.schedule_start) - _instant(evidence.notified_at)
    if notice >= timedelta(hours=336) or not _change_is_material(evidence.before, evidence.after):
        return None
    if not isinstance(evidence.exception, ChangeException):
        raise PayrollEvidenceError("The change needs a documented exception decision.")
    if evidence.exception is not ChangeException.NONE:
        if not isinstance(evidence.exception_record_id, UUID):
            raise PayrollEvidenceError("The change needs a specific exception record.")
        return None
    before = evidence.before.duration if evidence.before is not None else timedelta()
    after = evidence.after.duration if evidence.after is not None else timedelta()
    if notice < timedelta(hours=24):
        amount = 75 if after < before else 15
    elif notice < timedelta(hours=168):
        amount = 45 if after < before else 15
    else:
        amount = 20 if after < before else 10
    paid = _money(evidence.paid_amount)
    if paid and not isinstance(evidence.payment_record_id, UUID):
        raise PayrollEvidenceError("The prior payment needs a record linked to this change.")
    return _premium(evidence.scope, "NYC-FWW-CHANGE-PREMIUM", (evidence.change_id,), Decimal(amount), paid=paid)


def clopening_premium(evidence: ClopeningEvidence) -> CalculatedPremium | None:
    if not _confirmed(evidence.covered):
        return None
    if not _confirmed(evidence.attendance_confirmed):
        raise PayrollEvidenceError("Complete attendance evidence is required.")
    if evidence.first_shift_id == evidence.second_shift_id:
        raise PayrollEvidenceError("A pair requires distinct shift identities.")
    first, second = evidence.first_worked, evidence.second_worked
    if first is None or second is None:
        return None
    try:
        zone = ZoneInfo(evidence.timezone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise PayrollEvidenceError("The applicable time zone is unavailable.") from None
    gap = _instant(second.start) - _instant(first.end)
    if gap < timedelta():
        raise PayrollEvidenceError("Overlapping or reversed attendance requires payroll review.")
    if first.start.astimezone(zone).date() == second.start.astimezone(zone).date() or gap >= timedelta(hours=11):
        return None
    return _premium(evidence.scope, "NYC-FWW-CLOPEN", (evidence.first_shift_id, evidence.second_shift_id), Decimal(100))
