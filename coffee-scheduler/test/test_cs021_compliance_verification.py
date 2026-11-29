"""CS-021 / F19 compliance verification-pass tests.

These pin the *encoded meaning* of the rules CS-021 promotes to VERIFIED against the
primary sources (NY Labor Law s162, 12 NYCRR 146-1.6), independent of the workbook's
own constants, plus the promotion-discipline invariants (which rows may carry
VERIFIED / verified_on and which stay VERIFY with a documented blocker).

Statutory-threshold tests (AC1-AC4) build Rule objects with explicit literal values so a
drift in the workbook cannot make them pass vacuously. AC5/AC6 read the canonical workbook
because the workbook's verification status is the artifact under verification.

Run: python3 -m pytest test/test_cs021_compliance_verification.py -q
"""

import sys
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coffee-scheduler"))

from compliance.engine import (  # noqa: E402
    Break,
    ComplianceConfigError,
    Proposal,
    Rule,
    evaluate,
)

NY = ZoneInfo("America/New_York")
TENANT = "00000000-0000-0000-0000-000000000001"
WORKBOOK = ROOT / "data" / "coffee_shop_labor_rules.xlsx"

# The CS-021 promotion decision, encoded once. Former-VERIFY rows the evidence pass
# promotes (source-supported AND fully engine-evaluable) vs. the ones that stay VERIFY
# because their behavior is materially incomplete (see docs/compliance/CS-021-evidence-matrix.md).
PROMOTED = frozenset({"NY-SPREAD-10H", "NY-MEAL-EARLY-LATE-START", "NY-MEAL-EVENING"})
STAY_VERIFY = frozenset({
    "NY-CALLIN-HOSP", "FED-MINOR-1415-OCCUPATION", "NYC-FWW-CHANGE-PREMIUM",
    "NYC-FWW-CLOPEN", "NYC-ESSTA-NO-REPLACE", "NYC-FPC-COVERAGE",
})
STAY_ASSUMPTION = frozenset({"NY-TIPCREDIT-EXCLUDED"})


def _rule(**kwargs):
    base = dict(
        rule_id="RULE", jurisdiction="NY-STATE", enforcement="HARD",
        applies_age_min=None, applies_age_max=None, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="rate", operator=">=", value_num=Decimal("17"), value_text=None, unit="USD",
        consequence=None, waivable_by_consent=False, waiver_doc_required=False,
        priority=10, effective_from=date(2026, 1, 1), effective_to=None,
        verification_status="VERIFIED",
    )
    base.update(kwargs)
    return Rule(**base)


def _snapshot(rules, **kwargs):
    from compliance.engine import Employee, Snapshot
    base = dict(
        tenant_id=TENANT, timezone="America/New_York", jurisdictions=("NY-STATE", "NYC"),
        employer_flags={"fww_covered": False},
        employee=Employee(1003, date(1980, 5, 27), Decimal("25"), False, False, True),
        rules=tuple(rules), waivers=(), days={},
        labor_days={2026: date(2026, 9, 7)}, wage_floor=Decimal("17"),
    )
    base.update(kwargs)
    return Snapshot(**base)


def _proposal(**kwargs):
    from compliance.engine import CrewMember
    start = datetime(2026, 11, 18, 9, 0, tzinfo=NY)
    base = dict(
        tenant_id=TENANT, location_id=5, employee_id=1003, role="Barista",
        start_at=start, end_at=start + timedelta(hours=6), breaks=[],
        week_start=date(2026, 11, 16), week_shifts=[], week_complete=True,
        crew=[CrewMember(1003, True, "lead")], crew_complete=True,
    )
    base.update(kwargs)
    return Proposal(**base)


def _labor_rows():
    import openpyxl
    book = openpyxl.load_workbook(WORKBOOK, data_only=True)
    sheet = book["Labor_Rules"]
    rows = list(sheet.iter_rows(values_only=True))
    header = list(rows[0])
    return [dict(zip(header, r, strict=False)) for r in rows[1:] if r and r[0]]


class SpreadOfHours(unittest.TestCase):
    """spec: F19.ac1 — 12 NYCRR 146-1.6 spread > 10h adds 1h at the basic minimum wage."""

    def _spread_rule(self):
        return _rule(
            rule_id="NY-SPREAD-10H", enforcement="SOFT_COST", metric="span_hours",
            operator="TRIGGER_WHEN_GT", value_num=Decimal("10"), unit="HOURS",
            consequence="Add 1 hr pay at basic minimum wage", priority=30,
        )

    # spec: F19.ac1
    def test_span_over_ten_hours_adds_one_hour_at_minimum_wage_not_regular_rate(self):
        start = datetime(2026, 11, 18, 8, 0, tzinfo=NY)
        end = start + timedelta(hours=10, minutes=30)  # 10.5h span, strictly over 10
        got = evaluate(
            _proposal(start_at=start, end_at=end),
            # regular rate 25, wage floor 17: premium must price at 17, not 25.
            snapshot=_snapshot([self._spread_rule()], wage_floor=Decimal("17")),
        )
        self.assertEqual(got.results[0].result, "PREMIUM")
        self.assertEqual(got.results[0].premium_cost_usd, Decimal("17.00"))

    # spec: F19.ac1 — exactly ten hours is not "greater than", so no premium.
    def test_span_of_exactly_ten_hours_adds_no_premium(self):
        start = datetime(2026, 11, 18, 8, 0, tzinfo=NY)
        got = evaluate(
            _proposal(start_at=start, end_at=start + timedelta(hours=10)),
            snapshot=_snapshot([self._spread_rule()]),
        )
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac1 — span is first-in to last-out including the gap, not hours worked.
    def test_span_counts_the_gap_between_two_shifts_in_one_day(self):
        s1 = datetime(2026, 11, 18, 7, 0, tzinfo=NY)
        from compliance.engine import ShiftSpan
        morning = ShiftSpan(s1, s1 + timedelta(hours=3))          # 07:00-10:00
        evening_s = datetime(2026, 11, 18, 19, 0, tzinfo=NY)
        evening = ShiftSpan(evening_s, evening_s + timedelta(hours=3))  # 19:00-22:00
        got = evaluate(
            _proposal(start_at=s1, end_at=s1 + timedelta(hours=3),
                      week_shifts=[morning, evening]),
            snapshot=_snapshot([self._spread_rule()]),
        )
        # 6 hours worked but a 15-hour spread -> premium owed.
        self.assertEqual(got.results[0].result, "PREMIUM")


class MidwayMeal(unittest.TestCase):
    """spec: F19.ac2 — NY Labor Law s162(4): >6h shift starting 13:00-06:00 needs a 45-min midway meal."""

    def _meal_rule(self):
        return _rule(
            rule_id="NY-MEAL-EARLY-LATE-START", metric="break_minutes", operator=">=",
            value_num=Decimal("45"), value_text="start 13:00-06:00", unit="MINUTES",
            consequence="Shift >6 hrs starting 13:00-06:00 needs 45-min meal midway", priority=41,
        )

    # spec: F19.ac2
    def test_midway_forty_five_minute_break_passes(self):
        start = datetime(2026, 11, 18, 14, 0, tzinfo=NY)
        end = start + timedelta(hours=7)  # >6h, midpoint 17:30
        mid = Break(start + timedelta(hours=3, minutes=10), start + timedelta(hours=3, minutes=55))
        got = evaluate(_proposal(start_at=start, end_at=end, breaks=[mid]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac2 — a 45-min break that is not midway does not satisfy the rule.
    def test_forty_five_minutes_at_shift_start_is_not_midway_and_fails(self):
        start = datetime(2026, 11, 18, 14, 0, tzinfo=NY)
        end = start + timedelta(hours=7)
        early = Break(start, start + timedelta(minutes=45))
        got = evaluate(_proposal(start_at=start, end_at=end, breaks=[early]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "FAIL")

    # spec: F19.ac2 — a six-hour shift is not "more than six hours"; the rule does not trigger.
    def test_six_hour_shift_does_not_trigger(self):
        start = datetime(2026, 11, 18, 14, 0, tzinfo=NY)
        got = evaluate(_proposal(start_at=start, end_at=start + timedelta(hours=6), breaks=[]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "PASS")


class EveningMeal(unittest.TestCase):
    """spec: F19.ac3 — NY Labor Law s162(3): start before 11:00 and end after 19:00 needs 20 min in 17:00-19:00."""

    def _meal_rule(self):
        return _rule(
            rule_id="NY-MEAL-EVENING", metric="break_minutes", operator=">=",
            value_num=Decimal("20"), value_text="17:00-19:00", unit="MINUTES",
            consequence="Workday from before 11:00 to after 19:00 needs extra 20-min evening meal",
            priority=42,
        )

    # spec: F19.ac3
    def test_twenty_minutes_inside_evening_window_passes(self):
        start = datetime(2026, 11, 18, 10, 0, tzinfo=NY)   # before 11:00
        end = datetime(2026, 11, 18, 20, 0, tzinfo=NY)     # after 19:00
        evening = Break(datetime(2026, 11, 18, 17, 30, tzinfo=NY),
                        datetime(2026, 11, 18, 17, 55, tzinfo=NY))  # 25 min inside window
        got = evaluate(_proposal(start_at=start, end_at=end, breaks=[evening]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac3 — a break outside 17:00-19:00 does not count toward the evening meal.
    def test_break_outside_the_window_fails(self):
        start = datetime(2026, 11, 18, 10, 0, tzinfo=NY)
        end = datetime(2026, 11, 18, 20, 0, tzinfo=NY)
        noon = Break(datetime(2026, 11, 18, 12, 0, tzinfo=NY),
                     datetime(2026, 11, 18, 12, 30, tzinfo=NY))  # 30 min, but at noon
        got = evaluate(_proposal(start_at=start, end_at=end, breaks=[noon]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "FAIL")

    # spec: F19.ac3 — a workday that ends before 19:00 does not trigger the evening meal.
    def test_day_not_spanning_both_edges_does_not_trigger(self):
        start = datetime(2026, 11, 18, 10, 0, tzinfo=NY)
        end = datetime(2026, 11, 18, 17, 0, tzinfo=NY)  # ends at 17:00, not after 19:00
        got = evaluate(_proposal(start_at=start, end_at=end, breaks=[]),
                       snapshot=_snapshot([self._meal_rule()]))
        self.assertEqual(got.results[0].result, "PASS")


class NoInventedPremium(unittest.TestCase):
    """spec: F19.ac4 — a prose tiered premium_amount must raise, never invent a dollar figure."""

    # spec: F19.ac4
    def test_tiered_schedule_change_premium_raises_rather_than_scoring(self):
        change = _rule(
            rule_id="NYC-FWW-CHANGE-PREMIUM", jurisdiction="NYC", enforcement="SOFT_COST",
            metric="premium_amount", operator=None, value_num=None,
            value_text="Tiered $10-$75 by notice window and change type", unit="USD",
            consequence="Pay premium per change inside 14-day window", priority=71,
            verification_status="VERIFY",
        )
        with self.assertRaises(ComplianceConfigError):
            evaluate(_proposal(schedule_change=True), snapshot=_snapshot([change]))


class PromotionDiscipline(unittest.TestCase):
    """spec: F19.ac5 / F19.ac6 — only source-supported, fully-evaluable rules carry VERIFIED."""

    @classmethod
    def setUpClass(cls):
        cls.rows = {r["rule_id"]: r for r in _labor_rows()}

    # spec: F19.ac5
    def test_exactly_the_three_clean_rules_are_verified(self):
        for rid in PROMOTED:
            self.assertEqual(self.rows[rid]["verification_status"], "VERIFIED", rid)

    # spec: F19.ac5
    def test_blocked_rules_stay_verify_with_a_documented_blocker_and_no_verified_on(self):
        for rid in STAY_VERIFY:
            row = self.rows[rid]
            self.assertEqual(row["verification_status"], "VERIFY", rid)
            self.assertTrue((row.get("notes") or "").strip(), f"{rid} must name its blocker in notes")
            self.assertIn(row.get("verified_on"), (None, ""), f"{rid} must not carry verified_on")
        for rid in STAY_ASSUMPTION:
            self.assertEqual(self.rows[rid]["verification_status"], "ASSUMPTION", rid)
            self.assertIn(self.rows[rid].get("verified_on"), (None, ""), rid)

    # spec: F19.ac6
    def test_every_verified_row_has_verified_on_and_a_host_bearing_https_source_url(self):
        for rid, row in self.rows.items():
            if row["verification_status"] != "VERIFIED":
                continue
            self.assertTrue(row.get("verified_on"), f"{rid} VERIFIED without verified_on")
            parsed = urlparse(str(row.get("source_url") or ""))
            self.assertEqual(parsed.scheme, "https", f"{rid} source_url not https: {row.get('source_url')!r}")
            self.assertTrue(parsed.netloc, f"{rid} source_url has no host: {row.get('source_url')!r}")


if __name__ == "__main__":
    unittest.main()
