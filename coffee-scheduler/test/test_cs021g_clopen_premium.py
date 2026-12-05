"""Offline coverage for the worked clopening premium and its solver quote."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from compliance.engine import ComplianceConfigError, Employee, Proposal, Rule, ShiftSpan, Snapshot, Waiver, judge
from compliance.premium_quotes import schedule_scoped_premium_quotes
from contracts.forecast import CANONICAL_TZ
from contracts.premium import PremiumQuote

RULE_ID = "NYC-FWW-CLOPEN"
NY = ZoneInfo(CANONICAL_TZ)
AMOUNT = Decimal("87.25")
IDENTITY = ("demo", "coffee-co", 42, "2026-11-17", "2026-11-18", RULE_ID)


def _at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=NY)


def _snapshot(amount=AMOUNT, *, consent=False):
    rule = Rule(
        rule_id=RULE_ID, jurisdiction="NYC", enforcement="SOFT_COST",
        applies_age_min=None, applies_age_max=None, applies_school_status=None,
        applies_day_type=None, applies_season=None, requires_employer_flag="fww_covered=TRUE",
        metric="rest_hours_between_shifts", operator=">=", value_num=Decimal(11), value_text=None,
        unit="HOURS", consequence=None, waivable_by_consent=True, waiver_doc_required=True,
        priority=72, effective_from=date(2026, 1, 1), effective_to=None, verification_status="VERIFY",
        premium_amount_usd=amount,
    )
    waiver = Waiver("consent", 42, RULE_ID, date(2026, 1, 1), None, "signed")
    return Snapshot(
        tenant_id="demo", timezone=CANONICAL_TZ, jurisdictions=("NYC",),
        employer_flags={"fww_covered": True},
        employee=Employee(42, date(1990, 1, 1), Decimal(20), False, False, False),
        rules=(rule,), waivers=(waiver,) if consent else (), days={}, labor_days={}, wage_floor=None,
    )


def _pair(close_start=None, close_end=None, open_start=None):
    close = ShiftSpan(close_start or _at(17, 17), close_end or _at(17, 23), "close", 5)
    start = open_start or _at(18, 8)
    opening = ShiftSpan(start, start + timedelta(hours=4), "open", 5)
    return Proposal(
        tenant_id="demo", location_id=5, employee_id=42, role="Barista",
        start_at=opening.start, end_at=opening.end, breaks=[], week_complete=True,
        week_shifts=[close, opening], shift_id=opening.shift_id, employer_id="coffee-co",
    )


# spec: F19.ac16
class TestWorkedClopening:
    # spec: F19.ac16
    @pytest.mark.parametrize("consent", [False, True])
    def test_structured_price_applies_regardless_of_consent(self, consent):
        snapshot, proposal = _snapshot(consent=consent), _pair()
        result, = judge(snapshot, proposal).binding
        assert result.result == "PREMIUM"
        assert result.premium_cost_usd == AMOUNT
        assert result.bound == Decimal(11)
        assert result.waived_by is None
        assert f"pair={IDENTITY!r}" in result.reason

    # spec: F19.ac16
    def test_repeated_pair_has_one_stable_identity(self):
        proposal = _pair()
        rerun = replace(proposal, week_shifts=list(reversed(proposal.week_shifts)))
        results = [judge(_snapshot(), item).results[0] for item in (proposal, rerun)]
        assert {result.pair_identity for result in results} == {IDENTITY}

    # spec: F19.ac16
    @pytest.mark.parametrize("consent", [False, True])
    def test_solver_producer_quotes_a_pair_once(self, consent):
        snapshot, proposal = _snapshot(consent=consent), _pair()
        proposal = replace(proposal, week_shifts=[replace(span, worked=False) for span in proposal.week_shifts])
        assert judge(snapshot, proposal).results[0].premium_cost_usd is None
        inputs = SimpleNamespace(clopening_evaluations=((snapshot, proposal), (snapshot, proposal)))
        assert schedule_scoped_premium_quotes(inputs) == (
            PremiumQuote(RULE_ID, 8725, "pair", IDENTITY, consent_required=True),
        )


# spec: F19.ac16
class TestClopeningBoundaries:
    # spec: F19.ac16
    @pytest.mark.parametrize("minute", [0, 1])
    def test_no_premium_at_or_above_threshold(self, minute):
        result, = judge(_snapshot(), _pair(open_start=_at(18, 10, minute))).results
        assert result.result == "PASS"
        assert result.premium_cost_usd is None

    # spec: F19.ac16
    def test_same_civil_day_is_excluded(self):
        proposal = _pair(_at(18, 1), _at(18, 6))
        result, = judge(_snapshot(), proposal).results
        assert result.result == "PASS"
        assert result.premium_cost_usd is None

    # spec: F19.ac16
    @pytest.mark.parametrize(
        ("month", "day", "open_hour"), [(3, 8, 12), (11, 1, 10)],
        ids=["spring-forward", "fall-back"],
    )
    def test_overnight_close_across_dst_uses_elapsed_rest(self, month, day, open_hour):
        close_end = datetime(2026, month, day, 0, 30, tzinfo=NY)
        close_start = close_end - timedelta(hours=6)
        opening = close_end.replace(hour=open_hour, minute=0)
        result, = judge(_snapshot(), _pair(close_start, close_end, opening)).results
        assert result.result == "PREMIUM"
        assert result.premium_cost_usd == AMOUNT
        assert "rest 10.5h" in result.reason
        assert result.pair_identity == (
            "demo", "coffee-co", 42, close_start.date().isoformat(), opening.date().isoformat(), RULE_ID,
        )


# spec: F19.ac16
class TestClopeningEvidence:
    # spec: F19.ac16
    @pytest.mark.parametrize("amount", [None, Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal(0)])
    def test_invalid_amount_fails_closed(self, amount):
        with pytest.raises(ComplianceConfigError, match="premium_amount_usd"):
            judge(_snapshot(amount), _pair())

    # spec: F19.ac16
    @pytest.mark.parametrize("worked_index", [0, 1], ids=["opening-not-worked", "close-not-worked"])
    def test_one_worked_shift_is_insufficient(self, worked_index):
        proposal = _pair()
        proposal = replace(proposal, week_shifts=[proposal.week_shifts[worked_index]])
        result, = judge(_snapshot(), proposal).results
        assert result.result != "PREMIUM"
        assert result.premium_cost_usd is None

    # spec: F19.ac16
    def test_scheduled_only_close_does_not_establish_worked_pair(self):
        proposal = _pair()
        close, opening = proposal.week_shifts
        object.__setattr__(close, "worked", False)
        result, = judge(_snapshot(), replace(proposal, week_shifts=[close, opening])).results
        assert result.result == "FAIL"
        assert result.premium_cost_usd is None

    # spec: F19.ac16
    def test_unworked_shift_does_not_displace_the_worked_close(self):
        proposal = _pair()
        missed = ShiftSpan(_at(18, 4), _at(18, 6), "missed", 5, worked=False)
        proposal = replace(proposal, week_shifts=[*proposal.week_shifts, missed])
        result, = judge(_snapshot(), proposal).results
        assert result.result == "PREMIUM"
        assert result.pair_identity == IDENTITY


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
