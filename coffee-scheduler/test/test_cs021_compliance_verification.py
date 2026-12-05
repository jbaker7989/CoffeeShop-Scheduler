"""CS-021 / F19 compliance verification-pass tests.

These pin the *encoded meaning* of the one rule CS-021 promotes to VERIFIED against its primary
source (NY Labor Law s162(3)), the engine hardening the Codex audit required (contiguous clipped
meal windows, exact-second midway handling), and the promotion-discipline invariants (which rows
may carry VERIFIED / verified_on and which stay VERIFY with a documented blocker).

Statutory-threshold tests build Rule objects with explicit literal values so a drift in the
workbook cannot make them pass vacuously. The promotion-discipline tests read the canonical
workbook because the workbook's verification status is the artifact under verification.

After the Codex audit only NY-MEAL-EVENING is promoted: s162(3)'s "at least twenty minutes between
five and seven o'clock" has no placement ambiguity. NY-SPREAD-10H (unscoped wage floor, rounded/DST
hours, workday dedup) and NY-MEAL-EARLY-LATE-START (unsettled "midway" placement latitude) stay
VERIFY; see docs/compliance/CS-021-evidence-matrix.md.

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
    ComplianceUnavailable,
    CrewMember,
    Employee,
    Proposal,
    Rule,
    ScheduleChangeEvent,
    ShiftSpan,
    Snapshot,
    Waiver,
    evaluate,
)

NY = ZoneInfo("America/New_York")
TENANT = "00000000-0000-0000-0000-000000000001"
WORKBOOK = ROOT / "data" / "coffee_shop_labor_rules.xlsx"

# The CS-021 promotion decision after the Codex audit, plus the CS-021d/CS-022 approval encoded once.
# NY-MEAL-EVENING was promoted in the audit; NYC-FPC-COVERAGE is promoted by the CS-021d/CS-022 demo
# approval (2025-12-10) — re-encoded in the exact runtime supervision shape against NYC Health Code
# Article 81 §81.15(a). The seven that remain are blocked on a documented engine/evidence gap.
PROMOTED = frozenset({"NY-MEAL-EVENING", "NYC-FPC-COVERAGE"})
STAY_VERIFY = frozenset({
    "NY-SPREAD-10H", "NY-MEAL-EARLY-LATE-START", "NY-CALLIN-HOSP", "FED-MINOR-1415-OCCUPATION",
    "NYC-FWW-CHANGE-PREMIUM", "NYC-FWW-CLOPEN", "NYC-ESSTA-NO-REPLACE",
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


def _at(y, mo, d, h, mi, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=NY)


class EveningMeal(unittest.TestCase):
    """spec: F19.ac1 — NY LL 162(3): ONE contiguous >=20-min break inside 17:00-19:00 (promoted)."""

    def _rule(self):
        return _rule(
            rule_id="NY-MEAL-EVENING", metric="break_minutes", operator=">=",
            value_num=Decimal("20"), value_text="17:00-19:00", unit="MINUTES",
            consequence="Workday from before 11:00 to after 19:00 needs extra 20-min evening meal",
            priority=42,
        )

    def _eval(self, breaks):
        return evaluate(
            _proposal(start_at=_at(2026, 11, 18, 10, 0), end_at=_at(2026, 11, 18, 20, 0), breaks=breaks),
            snapshot=_snapshot([self._rule()]),
        ).results[0].result

    # spec: F19.ac1 — one contiguous 25-minute break inside the window passes.
    def test_one_contiguous_break_passes(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 17, 30), _at(2026, 11, 18, 17, 55))]), "PASS")

    # spec: F19.ac1 — two non-contiguous 10-minute breaks are NOT a 20-minute meal (no summing).
    def test_two_short_breaks_do_not_sum_to_a_meal(self):
        breaks = [Break(_at(2026, 11, 18, 17, 0), _at(2026, 11, 18, 17, 10)),
                  Break(_at(2026, 11, 18, 17, 30), _at(2026, 11, 18, 17, 40))]
        self.assertEqual(self._eval(breaks), "FAIL")

    # spec: F19.ac1 — a duplicated 15-minute break row cannot inflate the total to 30.
    def test_duplicate_break_rows_do_not_inflate(self):
        dup = Break(_at(2026, 11, 18, 17, 30), _at(2026, 11, 18, 17, 45))
        self.assertEqual(self._eval([dup, dup]), "FAIL")

    # spec: F19.ac1 — a break on a different local date contributes nothing to today's window.
    def test_break_on_a_different_local_date_is_not_counted(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 19, 17, 30), _at(2026, 11, 19, 18, 0))]), "FAIL")

    # spec: F19.ac1 — exact elapsed seconds: 19m59s fails, 20m00s passes.
    def test_exact_seconds_boundary(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 17, 30, 0), _at(2026, 11, 18, 17, 49, 59))]), "FAIL")
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 17, 30, 0), _at(2026, 11, 18, 17, 50, 0))]), "PASS")

    # spec: F19.ac1 — a break only partly inside the window counts only the part inside.
    def test_break_clipped_to_window(self):
        # 16:50-17:05 => only 5 minutes land inside 17:00-19:00.
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 16, 50), _at(2026, 11, 18, 17, 5))]), "FAIL")


class NoonMealRegression(unittest.TestCase):
    """spec: F19.ac1 — the shipped NY-MEAL-NOON (30-min) shares the fixed window handler."""

    def _rule(self):
        return _rule(
            rule_id="NY-MEAL-NOON", metric="break_minutes", operator=">=", value_num=Decimal("30"),
            value_text="11:00-14:00", unit="MINUTES",
            consequence="Shift >6 hrs spanning 11:00-14:00 needs 30-min meal in that window",
        )

    def _eval(self, breaks):
        # 09:00-16:00 is >6h and spans 11:00-14:00.
        return evaluate(
            _proposal(start_at=_at(2026, 11, 18, 9, 0), end_at=_at(2026, 11, 18, 16, 0), breaks=breaks),
            snapshot=_snapshot([self._rule()]),
        ).results[0].result

    # spec: F19.ac1
    def test_single_thirty_minute_break_passes(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 12, 0), _at(2026, 11, 18, 12, 30))]), "PASS")

    # spec: F19.ac1 — two 15-minute breaks are not a 30-minute meal.
    def test_split_breaks_fail(self):
        breaks = [Break(_at(2026, 11, 18, 12, 0), _at(2026, 11, 18, 12, 15)),
                  Break(_at(2026, 11, 18, 12, 30), _at(2026, 11, 18, 12, 45))]
        self.assertEqual(self._eval(breaks), "FAIL")


class MidwayMealHardening(unittest.TestCase):
    """spec: F19.ac2 — _midway_break is exact + clipped (row stays VERIFY on placement ambiguity)."""

    def _rule(self):
        return _rule(
            rule_id="NY-MEAL-EARLY-LATE-START", metric="break_minutes", operator=">=",
            value_num=Decimal("45"), value_text="start 13:00-06:00", unit="MINUTES",
            consequence="Shift >6 hrs starting 13:00-06:00 needs 45-min meal midway", priority=41,
        )

    def _eval(self, breaks):
        # 14:00-21:00 (>6h, starts in 13:00-06:00); midpoint 17:30.
        return evaluate(
            _proposal(start_at=_at(2026, 11, 18, 14, 0), end_at=_at(2026, 11, 18, 21, 0), breaks=breaks),
            snapshot=_snapshot([self._rule()]),
        ).results[0].result

    # spec: F19.ac2 — a 45-minute break covering the midpoint passes.
    def test_midpoint_break_passes(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 17, 10), _at(2026, 11, 18, 17, 55))]), "PASS")

    # spec: F19.ac2 — exact seconds: 44m59s across the midpoint fails.
    def test_exact_seconds_midway(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 17, 8, 0), _at(2026, 11, 18, 17, 52, 59))]), "FAIL")

    # spec: F19.ac2 — a break that does not cover the midpoint fails even at full length.
    def test_break_not_covering_midpoint_fails(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 14, 0), _at(2026, 11, 18, 14, 45))]), "FAIL")

    # spec: F19.ac2 — a break entirely outside the shift earns no credit.
    def test_out_of_shift_break_is_not_credited(self):
        self.assertEqual(self._eval([Break(_at(2026, 11, 18, 12, 0), _at(2026, 11, 18, 13, 0))]), "FAIL")


class DstMealPaths(unittest.TestCase):
    """spec: F19.ac2 — the meal paths measure REAL elapsed time across DST, not wall time.

    US 2026 transitions: spring-forward 2026-03-08 (02:00 EST→03:00 EDT), fall-back 2026-11-01
    (02:00 EDT→01:00 EST). A fall-back 00:00–06:00 shift is 7 real hours (not 6); a spring-forward
    00:00–07:00 shift is 6 real hours (not 7). Placement of the midway break stays unverified by
    plan — these pin only the DST-safe duration/trigger math, not the "midway" tolerance.
    """

    def _midway_rule(self):
        return _rule(
            rule_id="NY-MEAL-EARLY-LATE-START", metric="break_minutes", operator=">=",
            value_num=Decimal("45"), value_text="start 13:00-06:00", unit="MINUTES",
            consequence="Shift >6 hrs starting 13:00-06:00 needs 45-min meal midway", priority=41,
        )

    # spec: F19.ac2 — fall-back: 00:00–06:00 is 7 real hours (>6), so the meal rule triggers.
    def test_fall_back_shift_counts_seven_real_hours_and_triggers(self):
        got = evaluate(
            _proposal(start_at=_at(2026, 11, 1, 0, 0), end_at=_at(2026, 11, 1, 6, 0), breaks=[]),
            snapshot=_snapshot([self._midway_rule()]),
        )
        self.assertEqual(got.results[0].result, "FAIL")  # triggered, no midway break

    # spec: F19.ac2 — spring-forward: 00:00–07:00 is only 6 real hours (not >6), so it does not trigger.
    def test_spring_forward_shift_counts_six_real_hours_and_does_not_trigger(self):
        got = evaluate(
            _proposal(start_at=_at(2026, 3, 8, 0, 0), end_at=_at(2026, 3, 8, 7, 0), breaks=[]),
            snapshot=_snapshot([self._midway_rule()]),
        )
        self.assertEqual(got.results[0].result, "PASS")  # not triggered

    # spec: F19.ac2 — a break spanning fall-back is credited its real (2.5h), not wall (1.5h), length.
    def test_window_break_duration_is_real_time_across_fall_back(self):
        window_rule = _rule(
            rule_id="DST-WINDOW", metric="break_minutes", operator=">=", value_num=Decimal("120"),
            value_text="01:00-03:00", unit="MINUTES", consequence="needs 120-min meal in that window",
        )
        # 01:00 EDT -> 02:30 EST spans the fall-back: 2.5 real hours (wall shows 1.5).
        spanning = Break(_at(2026, 11, 1, 1, 0), _at(2026, 11, 1, 2, 30))
        got = evaluate(
            _proposal(start_at=_at(2026, 11, 1, 0, 0), end_at=_at(2026, 11, 1, 6, 0), breaks=[spanning]),
            snapshot=_snapshot([window_rule]),
        )
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac2 — the midpoint is the REAL midpoint (02:30 EST), not the wall midpoint (03:00).
    def test_midway_uses_real_midpoint_across_fall_back(self):
        # Real midpoint of 00:00–06:00 (7h) is 02:30 EST; a 45-min break 02:00–02:45 EST covers it,
        # though it would miss a naive 03:00 wall midpoint.
        covering = Break(_at(2026, 11, 1, 2, 0), _at(2026, 11, 1, 2, 45))
        got = evaluate(
            _proposal(start_at=_at(2026, 11, 1, 0, 0), end_at=_at(2026, 11, 1, 6, 0), breaks=[covering]),
            snapshot=_snapshot([self._midway_rule()]),
        )
        self.assertEqual(got.results[0].result, "PASS")


class EsstaProtectedLeave(unittest.TestCase):
    """spec: F19.ac7 — NYC ESSTA no-replacement engine behavior (covers safe/sick/prenatal; fails closed).

    The rule stays VERIFY (not promoted): no trusted runtime producer supplies `protected_leave` yet
    ([[CS-021h]]). These pin the engine contract: protected leave binds, missing/contradictory facts
    with a cover condition fail closed, and ordinary/normal paths are honored.
    """

    def _rule(self):
        return _rule(
            rule_id="NYC-ESSTA-NO-REPLACE", jurisdiction="NYC", enforcement="PROCESS",
            metric="process", operator=None, value_num=None,
            value_text="Cannot require employee to find replacement", unit="PROCESS",
            consequence="Agent owns coverage search", priority=80,
        )

    def _eval(self, **kw):
        return evaluate(_proposal(**kw), snapshot=_snapshot([self._rule()]))

    # spec: F19.ac7 — sick leave + required cover fails and binds under the stable rule ID.
    def test_sick_leave_required_cover_fails_and_binds(self):
        got = self._eval(call_out_reason="sick", requires_employee_to_find_cover=True)
        self.assertEqual(got.results[0].result, "FAIL")
        self.assertEqual(got.binding[0].rule_id, "NYC-ESSTA-NO-REPLACE")

    # spec: F19.ac7 — SAFE leave (not sick) with required cover also fails (the round-3 fix).
    def test_safe_leave_required_cover_fails(self):
        got = self._eval(protected_leave=True, requires_employee_to_find_cover=True)
        self.assertEqual(got.results[0].result, "FAIL")

    # spec: F19.ac7 — protected leave with a voluntary (not required) swap does not violate.
    def test_protected_leave_without_required_cover_passes(self):
        got = self._eval(protected_leave=True, requires_employee_to_find_cover=False)
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac7 — an EXPLICIT ordinary non-protected change may lawfully require finding cover (PASS).
    def test_ordinary_swap_requiring_cover_passes(self):
        got = self._eval(protected_leave=False, requires_employee_to_find_cover=True)
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac7 — the Codex repro: required cover with UNKNOWN applicability fails closed (raises).
    def test_required_cover_with_unknown_applicability_fails_closed(self):
        with self.assertRaises(ComplianceUnavailable):
            self._eval(requires_employee_to_find_cover=True)  # no reason, protected_leave None

    # spec: F19.ac7 — the Codex repro: required cover with CONTRADICTORY facts fails closed (raises).
    def test_required_cover_with_contradictory_facts_fails_closed(self):
        with self.assertRaises(ComplianceConfigError):
            self._eval(call_out_reason="sick", protected_leave=False, requires_employee_to_find_cover=True)

    # spec: F19.ac7 — a normal schedule with no cover condition is NOT interrupted (rule not applicable).
    def test_normal_schedule_is_not_interrupted(self):
        self.assertEqual(self._eval().results, ())  # no cover required, no protected leave

    # spec: F19.ac7 — real booleans are required; a non-bool flag is a config error, not a coercion.
    def test_non_bool_flags_are_rejected(self):
        with self.assertRaises(ComplianceConfigError):
            self._eval(protected_leave=1, requires_employee_to_find_cover=True)
        with self.assertRaises(ComplianceConfigError):
            self._eval(requires_employee_to_find_cover=1)

    # spec: F19.ac7 — the result text carries no leave-cause detail (privacy).
    def test_result_text_omits_cause(self):
        got = self._eval(call_out_reason="domestic_violence_shelter_intake", protected_leave=True,
                         requires_employee_to_find_cover=True)
        self.assertNotIn("domestic", got.results[0].reason.lower())
        self.assertNotIn("shelter", got.results[0].reason.lower())


class ClopenConsentGuard(unittest.TestCase):
    """spec: F19.ac8 — a generic consent waiver cannot flip a clopening FAIL to a waived PASS.

    The engine does not yet PRICE the $100 premium (CS-021g), so this does not claim consent cannot
    remove a premium; it keeps the obligation visible as a FAIL rather than letting consent waive it.
    """

    def _rule(self, *, waivable):
        return _rule(
            rule_id="NYC-FWW-CLOPEN", jurisdiction="NYC", enforcement="SOFT_COST",
            metric="rest_hours_between_shifts", operator=">=", value_num=Decimal("11"), unit="HOURS",
            value_text="Close-then-open needs consent + premium", waivable_by_consent=waivable,
            consequence="Premium per clopening if consented", priority=72, verification_status="VERIFY",
        )

    def _clopen_proposal(self):
        prior_end = datetime(2026, 11, 18, 1, 0, tzinfo=NY)  # 8h rest before the 09:00 start
        start = datetime(2026, 11, 18, 9, 0, tzinfo=NY)
        return _proposal(start_at=start, end_at=start + timedelta(hours=4),
                         week_shifts=[ShiftSpan(prior_end - timedelta(hours=6), prior_end)])

    # spec: F19.ac8 — with the rule NON-waivable, a consent waiver does not convert FAIL to PASS.
    def test_consent_waiver_does_not_suppress_when_not_waivable(self):
        waiver = Waiver("WV-CLOPEN", 1003, "NYC-FWW-CLOPEN", date(2026, 1, 1), None, "signed consent")
        got = evaluate(self._clopen_proposal(),
                       snapshot=_snapshot([self._rule(waivable=False)], waivers=(waiver,)))
        self.assertEqual(got.results[0].result, "FAIL")

    # spec: F19.ac8 — protection is INVARIANT to a stale waivable_by_consent=TRUE field (un-upgraded row).
    def test_consent_waiver_does_not_suppress_even_if_row_is_stale_waivable(self):
        waiver = Waiver("WV-CLOPEN", 1003, "NYC-FWW-CLOPEN", date(2026, 1, 1), None, "signed consent")
        got = evaluate(self._clopen_proposal(),
                       snapshot=_snapshot([self._rule(waivable=True)], waivers=(waiver,)))
        self.assertEqual(got.results[0].result, "FAIL")

    # spec: F19.ac8 — the non-waivable guard is scoped to the statutory clopening rule, NOT every
    # rest-hours rule: a company rest-policy rule stays consent-waivable.
    def test_company_rest_policy_rule_remains_waivable(self):
        policy = self._rule(waivable=True)
        policy = type(policy)(**{**policy.__dict__, "rule_id": "CO-REST-POLICY"})
        waiver = Waiver("WV-POLICY", 1003, "CO-REST-POLICY", date(2026, 1, 1), None, "signed consent")
        got = evaluate(self._clopen_proposal(), snapshot=_snapshot([policy], waivers=(waiver,)))
        self.assertEqual(got.results[0].result, "PASS")  # waived, because it is not the statutory rule

    # spec: F19.ac8 — the canonical workbook row is not waivable (data hygiene complements the engine guard).
    def test_canonical_clopen_row_is_not_waivable(self):
        rows = {r["rule_id"]: r for r in _labor_rows()}
        self.assertFalse(bool(rows["NYC-FWW-CLOPEN"]["waivable_by_consent"]))


class NoInventedPremium(unittest.TestCase):
    """spec: F19.ac3 — a prose tiered premium_amount must raise, never invent a dollar figure."""

    # spec: F19.ac3
    def test_tiered_schedule_change_premium_raises_rather_than_scoring(self):
        change = _rule(
            rule_id="NYC-FWW-CHANGE-PREMIUM", jurisdiction="NYC", enforcement="SOFT_COST",
            metric="premium_amount", operator=None, value_num=None,
            value_text="Tiered $10-$75 by notice window and change type", unit="USD",
            consequence="Pay premium per change inside 14-day window", priority=71,
            verification_status="VERIFY",
        )
        proposed = _proposal(employer_id="employer-1")
        proposed.schedule_change_event = ScheduleChangeEvent(
            original_shifts=(),
            changed_shifts=(ShiftSpan(proposed.start_at, proposed.end_at),),
            posted_on=proposed.start_at - timedelta(days=2),
            initiator="employer",
            change_impact="added",
        )
        with self.assertRaisesRegex(ComplianceConfigError, "premium tiers"):
            evaluate(proposed, snapshot=_snapshot([change], employer_flags={"fww_covered": True}))


class SpreadBehaviorUnverified(unittest.TestCase):
    """spec: F19.ac6 — the engine prices a spread premium, but NY-SPREAD-10H stays VERIFY.

    These document the current behavior; the row is NOT promoted because wage_floor is an unscoped
    max across rules and the per-workday premium identity is
    unresolved (see the evidence matrix). Promotion-discipline (ac4) asserts the VERIFY status.
    """

    def _rule(self):
        return _rule(
            rule_id="NY-SPREAD-10H", enforcement="SOFT_COST", metric="span_hours",
            operator="TRIGGER_WHEN_GT", value_num=Decimal("10"), unit="HOURS",
            consequence="Add 1 hr pay at basic minimum wage", priority=30,
        )

    # spec: F19.ac6 — over 10h prices one hour at the snapshot wage floor, not the regular rate.
    def test_span_over_ten_hours_prices_at_wage_floor(self):
        got = evaluate(
            _proposal(start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 18, 30)),
            snapshot=_snapshot([self._rule()], wage_floor=Decimal("17")),
        )
        self.assertEqual(got.results[0].result, "PREMIUM")
        self.assertEqual(got.results[0].premium_cost_usd, Decimal("17.00"))

    # spec: F19.ac6 — exactly ten hours is not "greater than".
    def test_span_of_exactly_ten_hours_no_premium(self):
        got = evaluate(
            _proposal(start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 18, 0)),
            snapshot=_snapshot([self._rule()]),
        )
        self.assertEqual(got.results[0].result, "PASS")

    # spec: F19.ac6 — the strict boundary uses elapsed seconds and survives DST changes.
    def test_spread_uses_exact_elapsed_time(self):
        cases = (
            (_at(2026, 11, 18, 8, 0), _at(2026, 11, 18, 18, 0, 1), "PREMIUM"),
            (_at(2026, 11, 18, 8, 0), _at(2026, 11, 18, 17, 59, 59), "PASS"),
            (_at(2026, 11, 1, 0, 0), _at(2026, 11, 1, 9, 30), "PREMIUM"),
            (_at(2026, 3, 8, 0, 0), _at(2026, 3, 8, 10, 30), "PASS"),
        )
        for start, end, expected in cases:
            with self.subTest(start=start, end=end):
                got = evaluate(
                    _proposal(start_at=start, end_at=end, week_start=start.date()),
                    snapshot=_snapshot([self._rule()]),
                )
                self.assertEqual(got.results[0].result, expected)


class PromotionDiscipline(unittest.TestCase):
    """spec: F19.ac4 / F19.ac5 — only source-supported, fully-evaluable rules carry VERIFIED."""

    @classmethod
    def setUpClass(cls):
        cls.rows = {r["rule_id"]: r for r in _labor_rows()}

    # spec: F19.ac4 — exactly NY-MEAL-EVENING of the former nine is promoted.
    def test_only_the_evening_meal_is_promoted(self):
        for rid in PROMOTED:
            self.assertEqual(self.rows[rid]["verification_status"], "VERIFIED", rid)

    # spec: F19.ac4 — the other seven stay VERIFY with a documented blocker and no verified_on.
    def test_blocked_rules_stay_verify_with_documented_blocker(self):
        self.assertEqual(len(STAY_VERIFY), 7)
        for rid in STAY_VERIFY:
            row = self.rows[rid]
            self.assertEqual(row["verification_status"], "VERIFY", rid)
            self.assertTrue((row.get("notes") or "").strip(), f"{rid} must name its blocker in notes")
            self.assertIn(row.get("verified_on"), (None, ""), f"{rid} must not carry verified_on")
        for rid in STAY_ASSUMPTION:
            self.assertEqual(self.rows[rid]["verification_status"], "ASSUMPTION", rid)
            self.assertIn(self.rows[rid].get("verified_on"), (None, ""), rid)

    # spec: F19.ac4 / F26.ac11 — after the CS-021d FPC promotion: 23 VERIFIED / 7 VERIFY / 1 ASSUMPTION.
    def test_overall_status_counts(self):
        counts = {}
        for row in self.rows.values():
            counts[row["verification_status"]] = counts.get(row["verification_status"], 0) + 1
        self.assertEqual(len(self.rows), 31)
        self.assertEqual(counts.get("VERIFIED"), 23)
        self.assertEqual(counts.get("VERIFY"), 7)
        self.assertEqual(counts.get("ASSUMPTION"), 1)

    # spec: F26.ac11 — the promoted NYC-FPC-COVERAGE row carries the exact runtime supervision shape
    # and the precise §81.15(a) citation (its effective_from stays the 2026-01-01 demo window start).
    def test_fpc_coverage_promoted_to_exact_supervision_shape(self):
        row = self.rows["NYC-FPC-COVERAGE"]
        self.assertEqual(row["verification_status"], "VERIFIED")
        self.assertEqual(row["metric"], "supervising_certified_staff_on_site")
        self.assertEqual(row["operator"], ">=")
        self.assertEqual(row["value_num"], 1)
        self.assertEqual(row["unit"], "HEADCOUNT")
        self.assertEqual(row["enforcement"], "HARD")
        self.assertEqual(row["jurisdiction"], "NYC")
        self.assertEqual(str(row["verified_on"])[:10], "2025-12-10")
        self.assertIn("§81.15(a)", row["source_citation"])

    # spec: F19.ac5 — every VERIFIED row has verified_on and a host-bearing https source_url.
    def test_every_verified_row_has_verified_on_and_https_source_url(self):
        for rid, row in self.rows.items():
            if row["verification_status"] != "VERIFIED":
                continue
            self.assertTrue(row.get("verified_on"), f"{rid} VERIFIED without verified_on")
            parsed = urlparse(str(row.get("source_url") or ""))
            self.assertEqual(parsed.scheme, "https", f"{rid} source_url not https: {row.get('source_url')!r}")
            self.assertTrue(parsed.netloc, f"{rid} source_url has no host: {row.get('source_url')!r}")


if __name__ == "__main__":
    unittest.main()
