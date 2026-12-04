"""CS-021e — typed tenant-scoped workday + date/scope-correct basic-minimum floor.

NY hospitality spread-of-hours (12 NYCRR 146-1.6) owes one hour at the *basic minimum wage*
for a covered workday whose first-start-to-last-end span exceeds ten hours. The premium's
substantiation has one remaining modeled gap (documented on the NY-SPREAD-10H row): the engine
derived the floor as the UNSCOPED MAX of every ``rate>=`` rule, ignoring the covered
jurisdiction and the effective date. These tests pin the two pieces CS-021e adds:

* ``engine.Workday`` — a typed, tenant-scoped civil workday with stable identity, an IANA zone
  and DST-correct UTC bounds, from which a per-workday premium quote identity is derived.
* ``engine.resolve_basic_minimum`` — the effective basic minimum for a covered workday, scoped
  by jurisdiction and workday date with uniqueness precedence, failing closed on ambiguity or
  absence, and never the employee's own (higher) wage.

The rule stays VERIFY; these model-and-test the floor so the row *can* be promoted separately.
"""

import os
import sys
import unittest
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compliance import engine
from compliance.engine import (
    ComplianceUnavailable,
    CrewMember,
    Employee,
    Proposal,
    Rule,
    Snapshot,
    Workday,
    resolve_basic_minimum,
)

NY = ZoneInfo("America/New_York")
TENANT = "11111111-1111-1111-1111-111111111111"


def _at(y, m, d, hh, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=NY)


def _rate(**kwargs):
    """A ``rate >= USD`` basic-minimum floor rule (shape of NYC-WAGE-MIN-2026)."""
    base = dict(
        rule_id="NYC-WAGE-MIN-2026", jurisdiction="NY-STATE", enforcement="PAY_ONLY",
        applies_age_min=None, applies_age_max=None, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="rate", operator=">=", value_num=Decimal("17"), value_text=None, unit="USD",
        consequence=None, waivable_by_consent=False, waiver_doc_required=False,
        priority=10, effective_from=date(2026, 1, 1), effective_to=None,
        verification_status="VERIFIED",
    )
    base.update(kwargs)
    return Rule(**base)


def _spread(**kwargs):
    base = dict(
        rule_id="NY-SPREAD-10H", jurisdiction="NY-STATE", enforcement="SOFT_COST",
        applies_age_min=None, applies_age_max=None, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="span_hours", operator="TRIGGER_WHEN_GT", value_num=Decimal("10"),
        value_text=None, unit="HOURS", consequence="Add 1 hr pay at basic minimum wage",
        waivable_by_consent=False, waiver_doc_required=False, priority=30,
        effective_from=date(2026, 1, 1), effective_to=None, verification_status="VERIFY",
    )
    base.update(kwargs)
    return Rule(**base)


def _snapshot(rules, **kwargs):
    base = dict(
        tenant_id=TENANT, timezone="America/New_York", jurisdictions=("NY-STATE", "NYC"),
        employer_flags={"fww_covered": False},
        # Employee's own wage ($25) is deliberately higher than the $17 floor: the spread
        # premium must price at the minimum, never the employee's rate.
        employee=Employee(1003, date(1980, 5, 27), Decimal("25"), False, False, True),
        rules=tuple(rules), waivers=(), days={},
        labor_days={2026: date(2026, 9, 7)}, wage_floor=None,
    )
    base.update(kwargs)
    return Snapshot(**base)


def _proposal(**kwargs):
    start = _at(2026, 11, 18, 8, 0)
    base = dict(
        tenant_id=TENANT, location_id=5, employee_id=1003, role="Barista",
        start_at=start, end_at=start + timedelta(hours=10, minutes=30), breaks=[],
        week_start=date(2026, 11, 16), week_shifts=[], week_complete=True,
        crew=[CrewMember(1003, True, "lead")], crew_complete=True,
    )
    base.update(kwargs)
    return Proposal(**base)


class WorkdayModel(unittest.TestCase):
    """spec: F10.ac5 — the workday is typed, tenant-scoped, and bounded in the tenant zone."""

    # spec: F10.ac5 — civil-day bounds come from the IANA zone, so a fall-back day is 25 real hours.
    def test_bounds_are_dst_correct(self):
        fall_back = Workday(TENANT, "emp-1", 1003, date(2026, 11, 1), "America/New_York")
        spring_fwd = Workday(TENANT, "emp-1", 1003, date(2026, 3, 8), "America/New_York")
        self.assertEqual(fall_back.end - fall_back.start, timedelta(hours=25))
        self.assertEqual(spring_fwd.end - spring_fwd.start, timedelta(hours=23))
        self.assertEqual(fall_back.start.utcoffset(), timedelta(0))

    # spec: F10.ac5 — identity is stable and keyed by tenant/employer/employee/date/premium kind.
    def test_quote_identity_is_stable_and_scoped(self):
        base = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "America/New_York")
        same = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "America/New_York")
        self.assertEqual(base.quote_key("NY-SPREAD-10H"), same.quote_key("NY-SPREAD-10H"))
        # A different employer, workday, or premium kind is a different entitlement.
        self.assertNotEqual(
            base.quote_key("NY-SPREAD-10H"),
            Workday(TENANT, "emp-2", 1003, date(2026, 11, 18), "America/New_York").quote_key("NY-SPREAD-10H"),
        )
        self.assertNotEqual(
            base.quote_key("NY-SPREAD-10H"),
            Workday(TENANT, "emp-1", 1003, date(2026, 11, 19), "America/New_York").quote_key("NY-SPREAD-10H"),
        )
        self.assertNotEqual(base.quote_key("NY-SPREAD-10H"), base.quote_key("NY-OT-WEEKLY"))

    # spec: F10.ac5 — an explicit non-midnight day_start shifts the civil-day bounds accordingly.
    def test_explicit_day_start_boundary(self):
        wd = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "America/New_York", time(4, 0))
        self.assertEqual(wd.start, datetime(2026, 11, 18, 9, 0, tzinfo=ZoneInfo("UTC")))  # 04:00 EST
        self.assertEqual(wd.end, datetime(2026, 11, 19, 9, 0, tzinfo=ZoneInfo("UTC")))

    # spec: F10.ac5 — an ambiguous/missing zone cannot silently become a guessed local midnight.
    def test_blank_zone_is_rejected(self):
        workday = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "")
        with self.assertRaises(engine.ComplianceConfigError):
            _ = workday.start

    # spec: F10.ac5 — DISCLOSED BOUNDARY: bounds are the tenant-zone CIVIL day (midnight-to-midnight).
    #
    # There is no approved explicit employer/workday boundary source in the schema (no employer-
    # declared workday start, no store-local zone distinct from the tenant zone). This model derives
    # the workday from the tenant IANA zone and the civil calendar date only. An employer whose
    # covered workday is defined on a non-midnight boundary is therefore NOT modeled here, which is
    # exactly why NY-SPREAD-10H stays VERIFY (fail-closed, not an activated payroll entitlement)
    # until such a source is approved. This test pins that boundary so the limitation is explicit in
    # the evidence rather than silently assumed.
    def test_workday_boundary_is_tenant_civil_day_only(self):
        workday = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "America/New_York")
        self.assertEqual(workday.start, datetime(2026, 11, 18, 5, 0, tzinfo=ZoneInfo("UTC")))
        self.assertEqual(workday.end, datetime(2026, 11, 19, 5, 0, tzinfo=ZoneInfo("UTC")))


class BasicMinimumResolution(unittest.TestCase):
    """spec: F19.ac6 — the basic minimum is scoped by jurisdiction and workday date."""

    DAY = date(2026, 11, 18)

    # spec: F19.ac6 — the single in-force NY floor resolves to its value.
    def test_single_floor_resolves(self):
        got = resolve_basic_minimum((_rate(),), ("NY-STATE", "NYC"), self.DAY)
        self.assertEqual(got, Decimal("17"))

    # spec: F19.ac6 — an out-of-jurisdiction higher floor is ignored (not an unscoped max).
    def test_other_jurisdiction_floor_is_not_the_max(self):
        foreign = _rate(rule_id="CA-WAGE", jurisdiction="CA-STATE", value_num=Decimal("20"))
        got = resolve_basic_minimum((_rate(), foreign), ("NY-STATE", "NYC"), self.DAY)
        self.assertEqual(got, Decimal("17"))

    # spec: F19.ac6 — an expired higher floor is ignored for a later workday (date scope).
    def test_expired_floor_is_not_the_max(self):
        expired = _rate(rule_id="NY-WAGE-2025", value_num=Decimal("18"),
                        effective_from=date(2025, 1, 1), effective_to=date(2026, 1, 1))
        got = resolve_basic_minimum((expired, _rate()), ("NY-STATE", "NYC"), self.DAY)
        self.assertEqual(got, Decimal("17"))

    # spec: F19.ac6 — two distinct in-scope floors fail closed instead of guessing precedence.
    def test_overlapping_distinct_floors_fail_closed(self):
        other = _rate(rule_id="NY-WAGE-ALT", value_num=Decimal("18"))
        with self.assertRaises(ComplianceUnavailable):
            resolve_basic_minimum((_rate(), other), ("NY-STATE", "NYC"), self.DAY)

    # spec: F19.ac6 — no applicable floor fails closed (never defaults to zero or the max).
    def test_no_applicable_floor_fails_closed(self):
        foreign = _rate(rule_id="CA-WAGE", jurisdiction="CA-STATE", value_num=Decimal("20"))
        with self.assertRaises(ComplianceUnavailable):
            resolve_basic_minimum((foreign,), ("NY-STATE", "NYC"), self.DAY)

    # spec: F19.ac6 — an unverified floor is not authoritative; alone it fails closed.
    def test_unverified_floor_is_not_authoritative(self):
        with self.assertRaises(ComplianceUnavailable):
            resolve_basic_minimum((_rate(verification_status="VERIFY"),), ("NY-STATE", "NYC"), self.DAY)

    # spec: F19.ac6 — no rate-floor rule at all returns None so a caller can fall back.
    def test_absent_rate_rule_returns_none(self):
        self.assertIsNone(resolve_basic_minimum((_spread(),), ("NY-STATE", "NYC"), self.DAY))

    # spec: F19.ac6 — a non-floor rate row (tip-credit WARN, no operator) is not a floor.
    def test_non_floor_rate_row_is_ignored(self):
        tip = _rate(rule_id="NY-TIPCREDIT-EXCLUDED", operator=None, value_num=None, unit=None)
        self.assertIsNone(resolve_basic_minimum((tip,), ("NY-STATE", "NYC"), self.DAY))


class ScopedFloorFlowsIntoPricing(unittest.TestCase):
    """spec: F19.ac6 — the spread premium prices at the scoped floor, not the unscoped max."""

    # spec: F19.ac6 — an out-of-jurisdiction $20 floor cannot inflate an NY $17 spread premium.
    def test_premium_uses_scoped_floor_not_max(self):
        foreign = _rate(rule_id="CA-WAGE", jurisdiction="CA-STATE", value_num=Decimal("20"))
        got = engine.evaluate(
            _proposal(), snapshot=_snapshot([_spread(), _rate(), foreign]),
        )
        spread = next(r for r in got.results if r.rule_id == "NY-SPREAD-10H")
        self.assertEqual(spread.result, "PREMIUM")
        self.assertEqual(spread.premium_cost_usd, Decimal("17.00"))

    # spec: F19.ac6 — exactly ten hours is below the strict trigger regardless of floor scope.
    def test_exactly_ten_hours_no_premium(self):
        start = _at(2026, 11, 18, 8, 0)
        got = engine.evaluate(
            _proposal(start_at=start, end_at=start + timedelta(hours=10)),
            snapshot=_snapshot([_spread(), _rate()]),
        )
        spread = next(r for r in got.results if r.rule_id == "NY-SPREAD-10H")
        self.assertEqual(spread.result, "PASS")

    # spec: F10.ac5 — the priced premium carries the typed per-workday quote identity for audit.
    def test_premium_reason_carries_workday_identity(self):
        got = engine.evaluate(
            _proposal(employer_id="emp-1"), snapshot=_snapshot([_spread(), _rate()]),
        )
        spread = next(r for r in got.results if r.rule_id == "NY-SPREAD-10H")
        expected = Workday(TENANT, "emp-1", 1003, date(2026, 11, 18), "America/New_York").quote_key("NY-SPREAD-10H")
        self.assertIn(str(expected), spread.reason)

    # spec: F19.ac6 — ambiguous in-scope floors fail the whole evaluation closed, not silently.
    def test_ambiguous_floor_fails_pricing_closed(self):
        other = _rate(rule_id="NY-WAGE-ALT", value_num=Decimal("18"))
        with self.assertRaises(ComplianceUnavailable):
            engine.evaluate(_proposal(), snapshot=_snapshot([_spread(), _rate(), other]))


class SpreadEmployerScope(unittest.TestCase):
    """spec: F19.ac6 — the spread span counts same-employer shifts and drops different-employer ones.

    Fixtures: the target assignment is 08:00-13:00 (5h) at store 1; a second 17:00-19:00 shift makes
    the first-start-to-last-end span 11h (> 10h) only if it is counted. With the authority's
    same-employer set {1, 2}, a store-2 shift counts (premium) and a store-99 shift does not (no
    premium), while the unscoped legacy path (spread_locations=None) counts either.
    """

    OWN_START = _at(2026, 11, 18, 8, 0)
    OWN_END = _at(2026, 11, 18, 13, 0)
    LATE = (_at(2026, 11, 18, 17, 0), _at(2026, 11, 18, 19, 0))

    def _eval(self, other_location, spread_locations):
        other = engine.ShiftSpan(self.LATE[0], self.LATE[1], location_id=other_location)
        proposal = _proposal(
            start_at=self.OWN_START, end_at=self.OWN_END, location_id=1,
            week_shifts=[other], spread_locations=spread_locations,
        )
        got = engine.evaluate(proposal, snapshot=_snapshot([_spread(), _rate()]))
        return next(r for r in got.results if r.rule_id == "NY-SPREAD-10H")

    # spec: F19.ac6 — a same-employer store-2 shift extends the covered workday span (premium).
    def test_same_employer_shift_counts(self):
        self.assertEqual(self._eval(2, frozenset({1, 2})).result, "PREMIUM")

    # spec: F19.ac6 — a different-employer shift is excluded, so the span stays 5h (no premium).
    def test_different_employer_shift_excluded(self):
        self.assertEqual(self._eval(99, frozenset({1, 2})).result, "PASS")

    # spec: F19.ac6 — with no authority scope the legacy path counts any store (proves scope is the cause).
    def test_unscoped_legacy_counts_any_store(self):
        self.assertEqual(self._eval(99, None).result, "PREMIUM")


class BoundaryWorkday(unittest.TestCase):
    """spec: F19.ac6 — a configured non-midnight workday boundary anchors the spread workday (BUG-086).

    With a 04:00 America/New_York boundary, the workday for a start runs [04:00, next 04:00). A 03:00
    shift belongs to the PREVIOUS calendar date's workday, so it is neither named by that day's quote
    identity nor combined with an 08:00-12:00 shift into one 12-hour span.
    """

    BOUNDARY = dict(workday_zone="America/New_York", workday_day_start=time(4, 0))

    def _snap(self):
        return _snapshot([_spread(), _rate()])

    # spec: F19.ac6 — a start before the boundary resolves to the previous calendar date's workday.
    def test_before_boundary_is_previous_workday(self):
        p = _proposal(start_at=_at(2026, 11, 18, 3, 0), end_at=_at(2026, 11, 18, 3, 30), **self.BOUNDARY)
        self.assertEqual(engine.authority_workday(p).local_date, date(2026, 11, 17))

    # spec: F19.ac6 — a start at/after the boundary resolves to the civil-date workday.
    def test_after_boundary_is_civil_date_workday(self):
        p = _proposal(start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 12, 0), **self.BOUNDARY)
        self.assertEqual(engine.authority_workday(p).local_date, date(2026, 11, 18))

    # spec: F19.ac6 — the boundary separates a 00:00-03:00 shift from an 08:00-12:00 shift (no premium).
    def test_boundary_separates_prior_shift(self):
        early = engine.ShiftSpan(_at(2026, 11, 18, 0, 0), _at(2026, 11, 18, 3, 0), location_id=2)
        got = engine.evaluate(
            _proposal(start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 12, 0), location_id=1,
                      week_shifts=[early], spread_locations=frozenset({1, 2}), **self.BOUNDARY),
            snapshot=self._snap(),
        )
        self.assertEqual(next(r for r in got.results if r.rule_id == "NY-SPREAD-10H").result, "PASS")

    # spec: F19.ac6 — RED without the fix: the legacy civil-date path combines the same civil day.
    def test_legacy_civil_combines_same_day(self):
        early = engine.ShiftSpan(_at(2026, 11, 18, 0, 0), _at(2026, 11, 18, 3, 0))
        got = engine.evaluate(
            _proposal(start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 12, 0), week_shifts=[early]),
            snapshot=self._snap(),
        )
        self.assertEqual(next(r for r in got.results if r.rule_id == "NY-SPREAD-10H").result, "PREMIUM")

    # spec: F19.ac6 — a shift that itself crosses the configured boundary fails closed.
    def test_cross_boundary_assignment_fails_closed(self):
        with self.assertRaises(engine.ComplianceUnavailable):
            engine.evaluate(
                _proposal(start_at=_at(2026, 11, 18, 2, 0), end_at=_at(2026, 11, 18, 8, 0), **self.BOUNDARY),
                snapshot=self._snap(),
            )

    # spec: F19.ac6 — the boundary is applied on UTC instants, so it survives the spring-forward DST day.
    def test_boundary_holds_across_spring_forward(self):
        # 2026-03-08 is the spring-forward day in America/New_York (02:00 EST -> 03:00 EDT).
        p = _proposal(start_at=_at(2026, 3, 8, 3, 30), end_at=_at(2026, 3, 8, 4, 0), **self.BOUNDARY)
        # 03:30 wall time is before the 04:00 boundary, so it is still the March 7 workday.
        self.assertEqual(engine.authority_workday(p).local_date, date(2026, 3, 7))

    # spec: F19.ac6 — a day_start inside the spring-forward gap is unrepresentable; fail closed.
    def test_dst_nonexistent_boundary_fails_closed(self):
        p = _proposal(start_at=_at(2026, 3, 8, 8, 0), end_at=_at(2026, 3, 8, 12, 0),
                      workday_zone="America/New_York", workday_day_start=time(2, 30))
        with self.assertRaises(engine.ComplianceUnavailable):
            engine.authority_workday(p)

    # spec: F19.ac6 — a day_start inside the fall-back repeated hour is ambiguous; fail closed.
    def test_dst_ambiguous_boundary_fails_closed(self):
        # 2026-11-01 is the fall-back day in America/New_York (02:00 EDT -> 01:00 EST): 01:30 repeats.
        p = _proposal(start_at=_at(2026, 11, 1, 8, 0), end_at=_at(2026, 11, 1, 12, 0),
                      workday_zone="America/New_York", workday_day_start=time(1, 30))
        with self.assertRaises(engine.ComplianceUnavailable):
            engine.authority_workday(p)

    def _overnight_workday(self, rule):
        # Nov 18 02:00-03:00 + same-employer Nov 17 14:00-16:00 both sit in the Nov 17 workday
        # (04:00 boundary); first-start-to-last-end spans 13 hours.
        prior = engine.ShiftSpan(_at(2026, 11, 17, 14, 0), _at(2026, 11, 17, 16, 0), location_id=2)
        return engine.evaluate(
            _proposal(start_at=_at(2026, 11, 18, 2, 0), end_at=_at(2026, 11, 18, 3, 0), location_id=1,
                      week_shifts=[prior], spread_locations=frozenset({1, 2}), **self.BOUNDARY),
            snapshot=_snapshot([rule, _rate()]),
        )

    # spec: F19.ac6 — a spread rule effective THROUGH the workday applies, not skipped by civil date (BUG-088).
    def test_spread_effective_window_uses_workday_date(self):
        rule = _spread(effective_from=date(2026, 1, 1), effective_to=date(2026, 11, 18))  # exclusive end Nov 18
        got = self._overnight_workday(rule)
        spread = [r for r in got.results if r.rule_id == "NY-SPREAD-10H"]
        self.assertEqual([r.result for r in spread], ["PREMIUM"])

    # spec: F19.ac6 — a spread rule not yet effective on the workday is correctly absent (inclusive start).
    def test_spread_not_yet_effective_on_workday(self):
        rule = _spread(effective_from=date(2026, 11, 18), effective_to=None)  # inclusive start Nov 18
        got = self._overnight_workday(rule)
        self.assertFalse([r for r in got.results if r.rule_id == "NY-SPREAD-10H"])


class EntitlementScopedState(unittest.TestCase):
    """spec: F75.ac1 — the entitlement identity binds the scoped assignment STATE, not just stores.

    The spread premium is always one hour at the floor, so two different same-store member
    configurations that both exceed ten hours carry the SAME amount. The identity must still differ so
    a prior acknowledgement of one is stale for the other (BUG-086 completion).
    """

    def _entitlement(self, late):
        own_start = _at(2026, 11, 18, 8, 0)
        proposal = _proposal(
            start_at=own_start, end_at=_at(2026, 11, 18, 12, 0), location_id=1,
            week_shifts=[engine.ShiftSpan(late[0], late[1], location_id=1)],
            spread_locations=frozenset({1}),
            workday_zone="America/New_York", workday_day_start=time(0),
        )
        snapshot = _snapshot([_spread(), _rate()])
        evaluation = engine.evaluate(proposal, snapshot=snapshot)
        return engine.spread_entitlements(snapshot, proposal, evaluation)

    # spec: F75.ac1 — a same-store shift at a different time keeps the amount but changes the identity.
    def test_same_amount_same_store_change_changes_identity(self):
        a = self._entitlement((_at(2026, 11, 18, 19, 0), _at(2026, 11, 18, 20, 0)))  # span 8-20 = 12h
        b = self._entitlement((_at(2026, 11, 18, 21, 0), _at(2026, 11, 18, 22, 0)))  # span 8-22 = 14h
        self.assertTrue(a and b)
        self.assertEqual(a[0][0], b[0][0])  # same workday quote key (tenant/employer/employee/day/kind)
        self.assertNotEqual(a, b)  # but the scoped assignment state differs -> stale acknowledgement

    # spec: F75.ac1 — re-dating the applicable rate (same id and value) changes the identity (BUG-086 AC).
    def test_redated_rate_version_changes_identity(self):
        def ent(rate_from):
            snapshot = _snapshot([_spread(), _rate(effective_from=rate_from)])
            proposal = _proposal(
                start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 12, 0), location_id=1,
                week_shifts=[engine.ShiftSpan(_at(2026, 11, 18, 19, 0), _at(2026, 11, 18, 20, 0), location_id=1)],
                spread_locations=frozenset({1}), workday_zone="America/New_York", workday_day_start=time(0),
            )
            return engine.spread_entitlements(snapshot, proposal, engine.evaluate(proposal, snapshot=snapshot))
        jan = ent(date(2026, 1, 1))
        nov = ent(date(2026, 11, 1))
        self.assertTrue(jan and nov)
        self.assertEqual(jan[0][0], nov[0][0])  # same workday/premium identity and same $ amount
        self.assertNotEqual(jan, nov)  # but the bound rate version (effective_from) differs -> stale


class QuoteIdentityFingerprint(unittest.TestCase):
    """spec: F75.ac1 — the CS-079 quote fingerprint binds the typed entitlement identity.

    The acknowledgement a claimant signs must key on WHICH entitlement (tenant, employer, employee,
    workday, premium kind), not only the premium amounts, so a material change to the entitlement
    invalidates a stale acknowledgement. A tenant with no authority (identity None) keeps the exact
    legacy fingerprint, so existing quote/claim behavior is preserved.
    """

    OPENING = {"id": "00000000-0000-0000-0000-0000000000aa", "schedule_version": 3}
    PREMIUMS = [["NY-SPREAD-10H", "17.00"]]

    def _identity(self, employer):
        wd = Workday(TENANT, employer, 11, date(2026, 11, 18), "America/New_York")
        return [list(wd.quote_key("NY-SPREAD-10H"))]

    # spec: F75.ac1 — no authority (identity None) reproduces the pre-authority fingerprint exactly.
    def test_identity_none_preserves_legacy_fingerprint(self):
        import hashlib
        import json

        from api.open_shift_claims import _price_fingerprint
        legacy = hashlib.sha256(
            json.dumps(["00000000-0000-0000-0000-0000000000aa", 3, 11, self.PREMIUMS], sort_keys=True).encode()
        ).hexdigest()
        self.assertEqual(_price_fingerprint(self.OPENING, 11, self.PREMIUMS, None), legacy)

    # spec: F75.ac1 — binding an identity changes the signature, and a different employer makes it stale.
    def test_identity_binds_and_detects_entitlement_change(self):
        from api.open_shift_claims import _price_fingerprint
        legacy = _price_fingerprint(self.OPENING, 11, self.PREMIUMS, None)
        bound = _price_fingerprint(self.OPENING, 11, self.PREMIUMS, self._identity("EMP-ORG-001"))
        other = _price_fingerprint(self.OPENING, 11, self.PREMIUMS, self._identity("EMP-ORG-002"))
        self.assertNotEqual(bound, legacy)
        self.assertNotEqual(bound, other)


DSN = os.environ.get("DATABASE_URL", "postgresql://coffeeshop:coffeeshop@localhost:5432/coffeeshop")
_SKIP = None
if not os.environ.get("CS061B_DATABASE_INTEGRATION"):
    _SKIP = "set CS061B_DATABASE_INTEGRATION=1 and a disposable DATABASE_URL to run the PostgreSQL path"
else:
    try:
        import psycopg

        with psycopg.connect(DSN, connect_timeout=3) as _c:
            _c.execute("SELECT 1")
    except Exception as exc:  # pragma: no cover - environment-gated
        _SKIP = f"psycopg or database unavailable: {exc}"

DEMO_TENANT = "00000000-0000-0000-0000-000000000001"


@unittest.skipIf(_SKIP is not None, _SKIP or "")
class CanonicalPostgresFloor(unittest.TestCase):
    """spec: F19.ac6 — the scoped floor resolves against the real seeded canonical rows.

    Loads the maven-demo snapshot through the real PostgreSQL ``_read_snapshot`` path (migrate →
    ETL → seed_rule_templates, exactly as CI seeds it) and proves the basic minimum is the scoped
    NY $17 floor, then prices a >10h canonical spread span at it end-to-end.
    """

    def test_db_snapshot_resolves_scoped_floor_and_prices_spread(self):
        start = _at(2026, 11, 18, 8, 0)
        proposal = Proposal(
            tenant_id=DEMO_TENANT, location_id=1, employee_id=1003, role="Barista",
            start_at=start, end_at=start + timedelta(hours=10, minutes=30), breaks=[],
            week_start=date(2026, 11, 16),
            week_shifts=[engine.ShiftSpan(start, start + timedelta(hours=10, minutes=30))],
            week_complete=True,
        )
        snapshot = engine.load_snapshot(proposal, dsn=DSN)
        # The unscoped max of every seeded rate row must not leak in: the one verified NY floor is $17.
        self.assertEqual(snapshot.wage_floor, Decimal("17"))
        self.assertEqual(
            resolve_basic_minimum(snapshot.rules, snapshot.jurisdictions, date(2026, 11, 18)),
            Decimal("17"),
        )
        # Price the canonical spread rule alone (publish filters rules per rule set) using the real
        # DB-loaded Rule rows, proving the scoped floor flows into the priced premium end-to-end.
        spread_rules = tuple(
            rule for rule in snapshot.rules
            if rule.rule_id in {"NY-SPREAD-10H", "NYC-WAGE-MIN-2026"}
        )
        self.assertTrue(any(r.rule_id == "NY-SPREAD-10H" for r in spread_rules))
        got = engine.evaluate(proposal, snapshot=replace(snapshot, rules=spread_rules))
        spread = next(r for r in got.results if r.rule_id == "NY-SPREAD-10H")
        self.assertEqual(spread.result, "PREMIUM")
        self.assertEqual(spread.premium_cost_usd, Decimal("17.00"))
        # The canonical row is source-confirmed but stays VERIFY until promotion is approved.
        self.assertEqual(spread.verification_status, "VERIFY")


@unittest.skipIf(_SKIP is not None, _SKIP or "")
class EmployerWorkdayAuthorityDB(unittest.TestCase):
    """spec: F19.ac6 — the explicit employer/workday authority reads correctly under RLS.

    Fixtures are SELF-SEEDED, not demo-dependent: inside one rolled-back transaction the owner
    connection (which bypasses the SELECT-only grant and RLS) provisions a second employer
    ``EMP-ORG-002`` and authority rows mapping maven-demo stores 3 and 5 to ``EMP-ORG-001`` and store
    8 to ``EMP-ORG-002`` (America/New_York, midnight workday, effective 2026-01-01). The reads then
    run as the non-owner ``app_rw`` role with the tenant GUC set, exactly as a scheduling session
    does, so RLS and the grant are exercised. Everything rolls back, leaving no demo-seed dependency.
    """

    DAY = date(2026, 11, 18)

    def _conn(self):
        return psycopg.connect(DSN)

    def _seed(self, conn):
        conn.execute("INSERT INTO employer_config (tenant_id, employer_id) VALUES (%s, 'EMP-ORG-002')", (DEMO_TENANT,))
        for loc, emp in ((3, "EMP-ORG-001"), (5, "EMP-ORG-001"), (8, "EMP-ORG-002")):
            conn.execute(
                """INSERT INTO employer_workday_authority
                   (tenant_id, employer_id, location_id, zone, day_start, effective_from, source_ref)
                   VALUES (%s, %s, %s, 'America/New_York', '00:00', '2026-01-01', 'synthetic-cs021e-test')""",
                (DEMO_TENANT, emp, loc),
            )

    def _as_app_rw(self, conn):
        conn.execute("SET LOCAL ROLE app_rw")
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (DEMO_TENANT,))

    def test_reads_resolve_employer_zone_and_same_employer_set(self):
        with self._conn() as conn, conn.transaction(force_rollback=True):
            self._seed(conn)
            self._as_app_rw(conn)
            authority = engine.load_workday_authority(conn, DEMO_TENANT, 3, self.DAY)
            self.assertEqual(authority.employer_id, "EMP-ORG-001")
            self.assertEqual(authority.zone, "America/New_York")
            self.assertEqual(authority.day_start, time(0))
            # Same employer includes the adjacent store 5 and excludes the different-employer store 8.
            self.assertEqual(engine.same_employer_locations(conn, "EMP-ORG-001", self.DAY), frozenset({3, 5}))
            self.assertEqual(engine.same_employer_locations(conn, "EMP-ORG-002", self.DAY), frozenset({8}))

    def test_missing_authority_fails_closed(self):
        with self._conn() as conn, conn.transaction(force_rollback=True):
            self._seed(conn)
            self._as_app_rw(conn)
            # Store 3 has no row in force before its effective_from: the workday cannot be bounded.
            with self.assertRaises(engine.ComplianceUnavailable):
                engine.load_workday_authority(conn, DEMO_TENANT, 3, date(2025, 12, 31))

    def test_overlapping_employer_windows_are_rejected(self):
        # The exclusion constraint forbids two employers owning one store on overlapping days, so the
        # reader can never face an ambiguous owner.
        with self._conn() as conn, conn.transaction(force_rollback=True):
            self._seed(conn)
            with self.assertRaises(psycopg.errors.ExclusionViolation), conn.transaction():
                conn.execute(
                    """INSERT INTO employer_workday_authority
                       (tenant_id, employer_id, location_id, zone, day_start, effective_from, source_ref)
                       VALUES (%s, 'EMP-ORG-002', 3, 'America/New_York', '00:00', '2026-06-01', 'synthetic-dup')""",
                    (DEMO_TENANT,),
                )

    def test_day_start_is_required(self):
        # No column default: provisioning must state the civil-day boundary, never inherit a silent one.
        with self._conn() as conn, conn.transaction(force_rollback=True):
            with self.assertRaises(psycopg.errors.NotNullViolation), conn.transaction():
                conn.execute(
                    """INSERT INTO employer_workday_authority
                       (tenant_id, employer_id, location_id, zone, effective_from, source_ref)
                       VALUES (%s, 'EMP-ORG-001', 3, 'America/New_York', '2026-01-01', 'synthetic-missing-boundary')""",
                    (DEMO_TENANT,),
                )


@unittest.skipIf(_SKIP is not None, _SKIP or "")
class BoundaryWorkdayDB(unittest.TestCase):
    """spec: F19.ac6 — the non-midnight boundary flows from real PostgreSQL into evaluation (BUG-086).

    Self-seeded: a 04:00 America/New_York workday authority for maven-demo stores 3 and 5 (same
    employer EMP-ORG-001) is provisioned by the owner inside a rolled-back transaction, then read as
    the app_rw role under RLS. The DB-resolved zone/day_start and same-employer set drive the engine,
    so a prior-workday 00:00-03:00 shift is excluded while a same-workday 17:00-19:00 shift combines.
    """

    CIVIL = date(2026, 11, 18)

    def _authority_proposal(self, conn, week_shift):
        authority = engine.load_workday_authority(conn, DEMO_TENANT, 3, self.CIVIL)
        same = engine.same_employer_locations(conn, authority.employer_id, self.CIVIL)
        return _proposal(
            start_at=_at(2026, 11, 18, 8, 0), end_at=_at(2026, 11, 18, 12, 0), location_id=3,
            week_shifts=[week_shift], spread_locations=same,
            workday_zone=authority.zone, workday_day_start=authority.day_start,
        )

    def _run(self, week_shift):
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
            for loc in (3, 5):
                conn.execute(
                    """INSERT INTO employer_workday_authority
                       (tenant_id, employer_id, location_id, zone, day_start, effective_from, source_ref)
                       VALUES (%s, 'EMP-ORG-001', %s, 'America/New_York', '04:00', '2026-01-01', 'synthetic-bug086')""",
                    (DEMO_TENANT, loc),
                )
            conn.execute("SET LOCAL ROLE app_rw")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (DEMO_TENANT,))
            got = engine.evaluate(self._authority_proposal(conn, week_shift), snapshot=_snapshot([_spread(), _rate()]))
            return next(r for r in got.results if r.rule_id == "NY-SPREAD-10H").result

    # spec: F19.ac6 — a 00:00-03:00 shift is in the prior workday (04:00 boundary) and is not combined.
    def test_prior_workday_shift_excluded(self):
        early = engine.ShiftSpan(_at(2026, 11, 18, 0, 0), _at(2026, 11, 18, 3, 0), location_id=5)
        self.assertEqual(self._run(early), "PASS")

    # spec: F19.ac6 — a 17:00-19:00 same-workday shift combines into an 11-hour span (premium).
    def test_same_workday_shift_combined(self):
        late = engine.ShiftSpan(_at(2026, 11, 18, 17, 0), _at(2026, 11, 18, 19, 0), location_id=5)
        self.assertEqual(self._run(late), "PREMIUM")


@unittest.skipIf(_SKIP is not None, _SKIP or "")
class PublishAuthorityDB(unittest.TestCase):
    """spec: F19.ac6 — the real publish/claim core honors per-assignment employer and workday authority.

    Each test provisions a self-contained synthetic tenant (store 1, adult employee 900) in a
    rolled-back transaction and drives schedule_publish.check_assignments — the shared preflight/publish
    core — as the app_rw role. Nothing is committed; the draft stays a draft.
    """

    WEEK = date(2026, 11, 16)  # a Monday
    ZONE = "America/New_York"

    def _seed_tenant(self, conn):
        from uuid import uuid4
        tenant = str(uuid4())
        conn.execute("INSERT INTO tenants (id, slug, name, status, timezone) VALUES (%s,%s,'t','active',%s)",
                     (tenant, tenant.replace("-", "")[:20], self.ZONE))
        conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 1)", (tenant,))
        conn.execute(
            """INSERT INTO employees (tenant_id, employee_id, dob, hourly_rate, is_enrolled,
               has_other_employer, food_protection_cert) VALUES (%s,900,'1990-01-01',25,false,false,true)""",
            (tenant,),
        )
        return tenant

    def _row(self, start, end):
        from uuid import uuid4
        return {"shift_id": uuid4(), "location_id": 1, "start_at": start, "end_at": end,
                "role": "Barista", "station_id": None, "employee_id": 900,
                "is_meal_break_covered": False, "food_protection_cert": True,
                "is_key_holder": False, "skill_level": None}

    def _scope(self, conn, tenant):
        conn.execute("SET LOCAL ROLE app_rw")
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))

    def _check(self, conn, tenant, rows):
        from uuid import uuid4

        from api.schedule_publish import check_assignments
        return check_assignments(conn, tenant, uuid4(), self.WEEK, 1, date(2026, 11, 16),
                                 rows, {}, tenant_zone=ZoneInfo(self.ZONE))

    # spec: F19.ac6 — Tuesday's employer flags are not masked by Monday's cached snapshot.
    def test_per_assignment_employer_snapshot(self):
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
            tenant = self._seed_tenant(conn)
            conn.execute("INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s,'EMP-A',false)", (tenant,))
            conn.execute("INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s,'EMP-B',true)", (tenant,))
            # A federal HARD daily cap that applies only to the fww-covered employer.
            conn.execute(
                """INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, requires_employer_flag,
                   metric, operator, value_num, unit, effective_from, verification_status)
                   VALUES (%s,'FED-FWW-DAYCAP','US-FED','HARD','fww_covered=TRUE','hours_per_day','<=',2,'HOURS',
                           '2020-01-01','VERIFIED')""",
                (tenant,),
            )
            # The store's authority switches employer on Tuesday (EMP-A -> EMP-B), midnight workday.
            conn.execute(
                """INSERT INTO employer_workday_authority (tenant_id,employer_id,location_id,zone,day_start,effective_from,effective_to,source_ref)
                   VALUES (%s,'EMP-A',1,%s,'00:00','2026-11-16','2026-11-17','synthetic')""",
                (tenant, self.ZONE),
            )
            conn.execute(
                """INSERT INTO employer_workday_authority (tenant_id,employer_id,location_id,zone,day_start,effective_from,source_ref)
                   VALUES (%s,'EMP-B',1,%s,'00:00','2026-11-17','synthetic')""",
                (tenant, self.ZONE),
            )
            self._scope(conn, tenant)
            mon = self._row(_at(2026, 11, 16, 9, 0), _at(2026, 11, 16, 11, 0))  # 2h, EMP-A (fww false): rule n/a
            tue = self._row(_at(2026, 11, 17, 9, 0), _at(2026, 11, 17, 12, 0))  # 3h, EMP-B (fww true): rule FAILS
            issues = self._check(conn, tenant, [mon, tue])
            capped = [i for i in issues if i.get("rule_id") == "FED-FWW-DAYCAP"]
            self.assertTrue(capped, "Tuesday's fww-gated daily cap must bind under its own employer")
            self.assertEqual({i["shift_id"] for i in capped}, {str(tue["shift_id"])})

    # spec: F19.ac6 — a workday straddling an authority effective-date change fails closed.
    def test_effective_date_straddle_fails_closed(self):
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
            tenant = self._seed_tenant(conn)
            conn.execute("INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s,'EMP-A',false)", (tenant,))
            # Same employer, but the day_start boundary moves from 00:00 to 04:00 on Tuesday.
            conn.execute(
                """INSERT INTO employer_workday_authority (tenant_id,employer_id,location_id,zone,day_start,effective_from,effective_to,source_ref)
                   VALUES (%s,'EMP-A',1,%s,'00:00','2026-11-16','2026-11-17','synthetic')""",
                (tenant, self.ZONE),
            )
            conn.execute(
                """INSERT INTO employer_workday_authority (tenant_id,employer_id,location_id,zone,day_start,effective_from,source_ref)
                   VALUES (%s,'EMP-A',1,%s,'04:00','2026-11-17','synthetic')""",
                (tenant, self.ZONE),
            )
            self._scope(conn, tenant)
            # Tuesday 02:00 resolves (under the 04:00 boundary) to Monday's workday, which the old
            # 00:00 boundary governs: the boundaries disagree, so pricing must fail closed.
            straddle = self._row(_at(2026, 11, 17, 2, 0), _at(2026, 11, 17, 3, 0))
            issues = self._check(conn, tenant, [straddle])
            self.assertTrue(any("straddles" in i["reason"] for i in issues), issues)

    # spec: F19.ac6 — a spread rule effective through the workday is priced via the publish core (BUG-088).
    def test_bug088_spread_rule_effective_through_workday_is_priced(self):
        from uuid import uuid4

        from api.schedule_publish import check_assignments
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
            tenant = self._seed_tenant(conn)
            conn.execute("INSERT INTO stores (tenant_id, location_id) VALUES (%s, 2)", (tenant,))
            conn.execute("INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s,'EMP-A',false)", (tenant,))
            # Verified spread effective through Nov 17 (exclusive end Nov 18) and a HARD verified floor.
            conn.execute(
                """INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,
                   value_num,unit,effective_from,effective_to,verification_status,consequence)
                   VALUES (%s,'FED-SPREAD','US-FED','PAY_ONLY','span_hours','TRIGGER_WHEN_GT',10,'HOURS',
                           '2026-01-01','2026-11-18','VERIFIED','Add 1 hr pay at basic minimum wage')""",
                (tenant,),
            )
            conn.execute(
                """INSERT INTO labor_rules (tenant_id,rule_id,jurisdiction,enforcement,metric,operator,
                   value_num,unit,effective_from,verification_status)
                   VALUES (%s,'FED-RATE','US-FED','HARD','rate','>=',20,'USD','2020-01-01','VERIFIED')""",
                (tenant,),
            )
            for loc in (1, 2):
                conn.execute(
                    """INSERT INTO employer_workday_authority (tenant_id,employer_id,location_id,zone,day_start,effective_from,source_ref)
                       VALUES (%s,'EMP-A',%s,%s,'04:00','2026-01-01','synthetic')""",
                    (tenant, loc, self.ZONE),
                )
            self._scope(conn, tenant)
            target = self._row(_at(2026, 11, 18, 2, 0), _at(2026, 11, 18, 3, 0))  # Nov 18 02:00-03:00 at store 1
            other = {900: [engine.ShiftSpan(_at(2026, 11, 17, 14, 0), _at(2026, 11, 17, 16, 0), location_id=2)]}
            premiums = []
            issues = check_assignments(
                conn, tenant, uuid4(), self.WEEK, 1, date(2026, 11, 16), [target], other,
                changed_assignment=(target["shift_id"], 900), premiums=premiums,
                tenant_zone=ZoneInfo(self.ZONE),
            )
            self.assertEqual(issues, [])
            # The 13-hour Nov 17 workday span is priced because the rule is in force on Nov 17, even
            # though the civil shift date is Nov 18 and the rule's exclusive end is Nov 18.
            self.assertEqual(dict(premiums).get("FED-SPREAD"), "20.00")

    # spec: F19.ac6 — a verified DB spread with no governing authority fails closed (keeps demo VERIFY path).
    def test_verified_spread_without_authority_fails_closed(self):
        with psycopg.connect(DSN) as conn, conn.transaction(force_rollback=True):
            tenant = self._seed_tenant(conn)
            conn.execute("INSERT INTO employer_config (tenant_id, employer_id, fww_covered) VALUES (%s,'EMP-A',false)", (tenant,))
            conn.execute(
                """INSERT INTO labor_rules (tenant_id, rule_id, jurisdiction, enforcement, metric, operator,
                   value_num, unit, effective_from, verification_status, consequence)
                   VALUES (%s,'FED-SPREAD','US-FED','PAY_ONLY','span_hours','TRIGGER_WHEN_GT',10,'HOURS',
                           '2020-01-01','VERIFIED','Add 1 hr pay at basic minimum wage')""",
                (tenant,),
            )
            # No employer_workday_authority row for store 1: the verified spread has no authoritative data.
            self._scope(conn, tenant)
            shift = self._row(_at(2026, 11, 16, 9, 0), _at(2026, 11, 16, 12, 0))
            issues = self._check(conn, tenant, [shift])
            self.assertTrue(any("verified spread rule requires" in i["reason"].lower() for i in issues), issues)


if __name__ == "__main__":
    unittest.main()
