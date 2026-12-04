"""Synthetic payroll evidence for F19. These calculations never issue a payment."""

import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compliance.payroll_evidence import (
    AttendanceSegment,
    CallInEvidence,
    ChangeException,
    ClopeningEvidence,
    PayrollEvidenceError,
    PremiumScope,
    ScheduleChangeEvidence,
    ShiftInterval,
    call_in_premium,
    clopening_premium,
    schedule_change_premium,
)

SCOPE = PremiumScope(UUID(int=1), 1001)
FIRST = UUID(int=10)
SECOND = UUID(int=20)
EVENT = UUID(int=30)
ANCHOR = datetime(2027, 3, 15, 4, tzinfo=UTC)
D = Decimal


def interval(start, hours):
    return ShiftInterval(start, start + timedelta(hours=hours))


def report(**updates):
    evidence = CallInEvidence(
        scope=SCOPE, report_id=EVENT, covered=True, authorized_report=True,
        scheduled_seconds=(4 * 3600,), regularly_scheduled=False, attendance=(),
        basic_rate=D("17"),
    )
    return replace(evidence, **updates)


# spec: F19.ac16 — fixed schedules, the irregular floor, and valid shift-count tiers.
@pytest.mark.parametrize(("shift_hours", "fixed", "expected"), [
    ((2,), True, "34"), ((2,), False, "51"), ((2, 2), True, "68"),
    ((2, 2), False, "102"), ((2, 2, 2), False, "136"),
])
def test_call_in_guarantee(shift_hours, fixed, expected):
    evidence = report(scheduled_seconds=tuple(n * 3600 for n in shift_hours), regularly_scheduled=fixed)
    result = call_in_premium(evidence)
    assert result is not None
    assert result.amount == D(expected)


# spec: F19.ac16 — regular and overtime attendance stay outside the premium balance.
def test_call_in_attendance_paid_separately():
    result = call_in_premium(report(attendance=(
        AttendanceSegment(interval(ANCHOR, 1), D("22")),
        AttendanceSegment(interval(ANCHOR + timedelta(hours=1), 1), D("33")),
    )))
    assert result is not None
    assert (result.amount, result.attendance_wages) == (D("17"), D("55"))


# spec: F19.ac17 — malformed thresholds, absent authority and overlapping attendance fail closed.
@pytest.mark.parametrize("updates", [
    {"basic_rate": None}, {"basic_rate": D("NaN")}, {"attendance": None},
    {"scheduled_seconds": (14400, 14400)}, {"authorized_report": None},
    {"regularly_scheduled": None}, {"covered": None},
    {"attendance": (AttendanceSegment(interval(ANCHOR, 1), D("20")),) * 2},
])
def test_call_in_missing_or_ambiguous_evidence(updates):
    with pytest.raises(PayrollEvidenceError):
        call_in_premium(report(**updates))


def change(notice, *, after=None):
    start = ANCHOR + timedelta(days=3)
    return ScheduleChangeEvidence(
        scope=SCOPE, change_id=EVENT, covered=True, schedule_start=ANCHOR,
        notified_at=ANCHOR-notice, before=interval(start, 6), after=after,
        exception=ChangeException.NONE, consent=True,
    )


# spec: F19.ac18 — boundaries are evaluated from the original schedule's notice anchor.
@pytest.mark.parametrize(("offset", "expected"), [
    (timedelta(days=14, microseconds=1), None),
    (timedelta(days=14), None), (timedelta(days=14, microseconds=-1), "20"),
    (timedelta(days=7), "20"), (timedelta(days=7, microseconds=-1), "45"),
    (timedelta(hours=24), "45"), (timedelta(hours=24, microseconds=-1), "75"),
])
def test_schedule_change_tiers(offset, expected):
    result = schedule_change_premium(change(offset))
    assert (result.amount if result else None) == (D(expected) if expected else None)


# spec: F19.ac19 — consent, documented exception, and prior payment are independent.
def test_schedule_change_consent_and_exceptions():
    start = ANCHOR + timedelta(days=3)
    evidence = change(timedelta(days=6), after=interval(start + timedelta(hours=1), 6))
    assert schedule_change_premium(evidence).amount == D("15")
    assert schedule_change_premium(replace(evidence, consent=False)).amount == D("15")
    with pytest.raises(PayrollEvidenceError):
        schedule_change_premium(replace(evidence, exception=ChangeException.EMPLOYEE_REQUEST))
    assert schedule_change_premium(replace(
        evidence, exception=ChangeException.EMPLOYEE_REQUEST, exception_record_id=UUID(int=45),
    )) is None
    assert schedule_change_premium(replace(
        evidence, paid_amount=D("15"), payment_record_id=UUID(int=46),
    )).outstanding == D("0")
    assert schedule_change_premium(replace(evidence, after=interval(start + timedelta(minutes=15), 6))) is None


def closing(gap, *, consent=False):
    first = interval(datetime(2027, 11, 6, 22, tzinfo=UTC), 6)
    return ClopeningEvidence(
        scope=SCOPE, covered=True, timezone="America/New_York", first_shift_id=FIRST,
        second_shift_id=SECOND, first_worked=first, second_worked=interval(first.end + gap, 4),
        attendance_confirmed=True, consent=consent,
    )


# spec: F19.ac20 — a worked pair is priced across DST independently of consent.
def test_clopening_exact_rest_and_complete_attendance():
    assert clopening_premium(closing(timedelta(hours=11))) is None
    pair = closing(timedelta(hours=11, microseconds=-1))
    assert clopening_premium(pair).amount == D("100")
    assert clopening_premium(replace(pair, consent=True)).amount == D("100")
    assert clopening_premium(replace(pair, second_worked=None)) is None
    with pytest.raises(PayrollEvidenceError):
        clopening_premium(replace(pair, attendance_confirmed=None))


# spec: F19.ac21 — identity scopes replay by tenant and preserves correction identity.
def test_obligation_identity():
    first = call_in_premium(report())
    corrected = call_in_premium(report(basic_rate=D("18")))
    another_tenant = call_in_premium(report(scope=replace(SCOPE, tenant_id=UUID(int=2))))
    assert first.obligation_id == corrected.obligation_id
    assert first.obligation_id != another_tenant.obligation_id
    assert first.amount != corrected.amount


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
