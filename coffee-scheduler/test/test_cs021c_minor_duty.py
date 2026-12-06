"""CS-021c — evaluate minor eligibility by duty and equipment.

Refines F10.ac15 (the `role_eligibility` allow-list) with a typed, source-bound duty/equipment
evidence contract on the compliance Snapshot: an explicitly classified job is permitted only when
EVERY duty of the actual assignment is supported by trusted, complete, in-force evidence; otherwise
the conservative role-title allow-list is preserved. The rule stays VERIFY (F19.ac4) — the fixtures
are synthetic and no real-device classification is approved. See docs/sdd-cs021c.md.

Run: python3 -m pytest test/test_cs021c_minor_duty.py -q
"""

import sys
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coffee-scheduler"))

from agents.scheduler import constraints  # noqa: E402
from agents.scheduler.inputs import EmployeeInput, SolverInputs, StationInput  # noqa: E402
from agents.scheduler.shifts import ShiftSlot  # noqa: E402
from compliance.engine import (  # noqa: E402
    ComplianceConfigError,
    DayFacts,
    DutyFact,
    Employee,
    Proposal,
    Rule,
    Snapshot,
    StationDutyEvidence,
    classify_duty,
    evaluate,
)
from compliance.equipment_catalog import EquipmentClassification  # noqa: E402

NY = ZoneInfo("America/New_York")
TENANT = "00000000-0000-0000-0000-000000000001"
OTHER_TENANT = "00000000-0000-0000-0000-000000000002"
SHIFT_DAY = date(2026, 11, 18)


def _rule(**kwargs):
    base = dict(
        rule_id="FED-MINOR-1415-OCCUPATION", jurisdiction="US-FED", enforcement="HARD",
        applies_age_min=14, applies_age_max=15, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="role_eligibility", operator=None, value_num=None, value_text="Register",
        unit="ROLE", consequence="Block ineligible roles", waivable_by_consent=False,
        waiver_doc_required=False, priority=90, effective_from=date(2026, 1, 1),
        effective_to=None, verification_status="VERIFY",
    )
    base.update(kwargs)
    return Rule(**base)


def _minor(**kwargs):
    base = dict(
        employee_id=1001, dob=date(2011, 4, 21), hourly_rate=Decimal("16"),
        is_enrolled=True, has_other_employer=False, food_protection_cert=False,
    )
    base.update(kwargs)
    return Employee(**base)


# CS-021j: devices are cleared only by an approved catalog record. These SYNTHETIC test fixtures stand
# in for approved records so the duty-precedence tests below keep exercising a clearable device; the
# approval reference says they are not approved, and production ships an empty catalog.
TEST_CATALOG = tuple(
    EquipmentClassification(
        tenant_id=TENANT, classification_id=f"fixture-{key}", equipment_key=key,
        operation_code="operate_coffee_equipment", classification="PERMITTED",
        cfr_citation="29 CFR 570.34(i)",
        source_url="https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
                   "subpart-C/section-570.34",
        approval_reference="TEST-FIXTURE-NOT-APPROVED", approved_on=date(2026, 1, 1),
        effective_from=date(2026, 1, 1), effective_to=None,
    )
    for key in ("automatic_coffee_machine", "coffee_grinder_automatic")
)


def _snapshot(rules, *, station_duties=(), employee=None, station_location=None):
    from compliance.engine import Snapshot
    return Snapshot(
        tenant_id=TENANT, timezone="America/New_York", jurisdictions=("NY-STATE", "NYC"),
        employer_flags={"fww_covered": False}, employee=employee or _minor(),
        rules=tuple(rules), waivers=(), days={SHIFT_DAY: DayFacts(True, True)},
        labor_days={2026: date(2026, 9, 7)}, wage_floor=Decimal("17"),
        station_duties=tuple(station_duties),
        station_location=dict(station_location or {}),
        equipment_catalog=TEST_CATALOG,
    )


def _proposal(**kwargs):
    start = datetime(2026, 11, 18, 9, 0, tzinfo=NY)
    base = dict(
        tenant_id=TENANT, location_id=5, employee_id=1001, role="Barista",
        start_at=start, end_at=start + timedelta(hours=4), breaks=[],
        week_start=date(2026, 11, 16), week_shifts=[], week_complete=True,
        crew=None, crew_complete=False,
    )
    base.update(kwargs)
    return Proposal(**base)


def _duty(duty_code, *, device_class=None):
    return DutyFact(
        tenant_id=TENANT, location_id=5, station_id="ST-1", duty_code=duty_code,
        device_class=device_class, valid_from=date(2026, 1, 1), valid_to=None,
        provenance="ops-duty-sheet (synthetic)",
    )


def _evidence(duties, *, complete=True, station_id="ST-1", tenant_id=TENANT, location_id=5,
              valid_from=date(2026, 1, 1), valid_to=None, archived=False):
    return StationDutyEvidence(
        tenant_id=tenant_id, location_id=location_id, station_id=station_id,
        duties=tuple(duties), complete=complete, valid_from=valid_from, valid_to=valid_to,
        provenance="ops-duty-sheet (synthetic)", archived=archived,
    )


def _minor_result(evaluation):
    rows = [r for r in evaluation.results if r.rule_id == "FED-MINOR-1415-OCCUPATION"]
    assert len(rows) == 1, rows
    return rows[0]


class AgeAndLegalScope(unittest.TestCase):
    """spec: F10.ac15 — duty evidence governs only the minor age band; others keep their paths."""

    # spec: F10.ac15 — a 16-year-old is outside 14-15, so the occupation rule does not apply at all.
    def test_sixteen_year_old_is_out_of_scope(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot(
                [_rule()], employee=_minor(dob=date(2010, 4, 21)),
                station_duties=[_evidence([_duty("power_food_grinder")])],
            ),
        )
        self.assertEqual([r.rule_id for r in got.results], [])

    # spec: F10.ac15 — a 14-year-old is in scope and complete restricted evidence FAILs.
    def test_fourteen_year_old_is_in_scope(self):
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1",)),
            snapshot=_snapshot(
                [_rule()], employee=_minor(dob=date(2012, 4, 21)),
                station_duties=[_evidence([_duty("power_food_grinder")])],
            ),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")


class OccupationByDuty(unittest.TestCase):
    """spec: F10.ac15 — complete trusted duty evidence is authoritative over the role title."""

    # spec: F10.ac15 — complete evidence of only permitted duties permits a Barista the title list blocks.
    def test_complete_permitted_duties_permit_a_blocked_role(self):
        duties = [_duty("cashiering"), _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")]
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(duties)]),
        )
        self.assertEqual(_minor_result(got).result, "PASS")

    # spec: F10.ac15 — a restricted power food-grinder duty FAILs and binds, with an auditable reason.
    def test_restricted_duty_fails_and_binds(self):
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("cashiering"),
                                                                     _duty("power_food_grinder")])]),
        )
        row = _minor_result(got)
        self.assertEqual(row.result, "FAIL")
        self.assertIn("power_food_grinder", row.reason)
        self.assertIn("570.33", row.reason)
        self.assertIn("FED-MINOR-1415-OCCUPATION", {r.rule_id for r in got.binding})

    # spec: F10.ac15 — an "espresso" machine with no resolved operating class stays UNKNOWN -> FAIL.
    def test_ambiguous_device_stays_unknown_and_fails(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()],
                               station_duties=[_evidence([_duty("operate_espresso_machine")])]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — the same equipment with a resolved automatic-coffee class is permitted.
    def test_resolved_automatic_coffee_class_is_permitted(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(
                [_duty("cashiering"), _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")])]),
        )
        self.assertEqual(_minor_result(got).result, "PASS")

    # spec: F10.ac15 — every duty across a multi-station assignment is evaluated; one restricted FAILs.
    def test_multi_station_assignment_evaluates_all_segments(self):
        front = _evidence([_duty("cashiering")], station_id="ST-1")
        prep = _evidence([_duty("commercial_mixer")], station_id="ST-2")
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1", "ST-2")),
            snapshot=_snapshot([_rule()], station_duties=[front, prep]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — both stations permitted -> PASS.
    def test_multi_station_all_permitted_passes(self):
        front = _evidence([_duty("cashiering")], station_id="ST-1")
        bag = _evidence([_duty("bagging_carryout")], station_id="ST-2")
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1", "ST-2")),
            snapshot=_snapshot([_rule()], station_duties=[front, bag]),
        )
        self.assertEqual(_minor_result(got).result, "PASS")


class ConservativeFallback(unittest.TestCase):
    """spec: F10.ac15 — absent/incomplete/expired/archived/conflicting evidence keeps the allow-list."""

    # spec: F10.ac15 — no assignment_stations at all -> pure role-title allow-list (Register passes).
    def test_no_stations_uses_allow_list_pass(self):
        got = evaluate(_proposal(role="Register"), snapshot=_snapshot([_rule()]))
        self.assertEqual(_minor_result(got).result, "PASS")

    # spec: F10.ac15 — no stations, an unlisted role is blocked by the allow-list.
    def test_no_stations_uses_allow_list_fail(self):
        got = evaluate(_proposal(role="Barista"), snapshot=_snapshot([_rule()]))
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — absent evidence for a requested station -> allow-list, never broaden to PASS.
    def test_absent_evidence_does_not_broaden(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — an incomplete record cannot permit a blocked role (allow-list keeps FAIL).
    def test_incomplete_record_does_not_broaden(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("cashiering")], complete=False)]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a complete permitted record expired by the shift date reverts to the allow-list.
    def test_expired_evidence_reverts_to_allow_list(self):
        expired = _evidence([_duty("cashiering")], valid_from=date(2026, 1, 1), valid_to=date(2026, 11, 1))
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[expired]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — an archived record does not broaden eligibility.
    def test_archived_evidence_does_not_broaden(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("cashiering")], archived=True)]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — two conflicting active complete records for one station -> conservative allow-list.
    def test_conflicting_records_do_not_broaden(self):
        a = _evidence([_duty("cashiering")])
        b = _evidence([_duty("power_food_grinder")])
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[a, b]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")


class EvidenceIsolationAndAuthority(unittest.TestCase):
    """spec: F10.ac15 — the request/role cannot assert authority; isolation is enforced."""

    # spec: F10.ac15 — a cross-tenant permitted row is ignored (per-tenant isolation), not broadened.
    def test_cross_tenant_evidence_is_ignored(self):
        foreign = _evidence([_duty("cashiering")], tenant_id=OTHER_TENANT)
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[foreign]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a cross-store permitted row for another location is ignored (per-store isolation).
    def test_cross_store_evidence_is_ignored(self):
        other_store = _evidence([_duty("cashiering")], location_id=6)
        got = evaluate(
            _proposal(role="Barista", location_id=5, assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[other_store]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a malformed role_eligibility value_text is still a config error (allow-list path).
    def test_unreadable_rule_config_raises(self):
        with self.assertRaises(ComplianceConfigError):
            evaluate(_proposal(role="Register"),
                     snapshot=_snapshot([_rule(value_text="Restricted equipment/cooking tasks")]))


class Bug096CrossStoreStation(unittest.TestCase):
    """spec: F10.ac15 — BUG-096: duty evidence is bound to the station's CANONICAL store.

    The authenticated snapshot carries the canonical ``station_id -> location_id`` map. When it is
    known, an assignment station that is not a canonical station of the proposal's store — a
    cross-store reference (a station physically at another store) or a nonexistent station — cannot
    have its duties verified for this assignment, so the minor-occupation rule fails closed rather
    than consulting a self-reported (and possibly wrong-store) evidence row or deferring to the
    role-title allow-list. A legitimate same-store assignment is unaffected.
    """

    # spec: F10.ac15 — a wrong-store evidence row (claiming another store's station) cannot broaden.
    def test_cross_store_evidence_row_fails_closed(self):
        permitted = [_duty("cashiering"),
                     _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")]
        # A legacy/forged row that CLAIMS the store-18 station "18:BAR" belongs to store 17.
        mismatched = _evidence(permitted, station_id="18:BAR", location_id=17)
        got = evaluate(
            _proposal(role="Barista", location_id=17, assignment_stations=("18:BAR",)),
            snapshot=_snapshot([_rule()], station_duties=[mismatched],
                               station_location={"18:BAR": 18}),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a nonexistent station reference fails closed even for a title-permitted role.
    def test_nonexistent_station_reference_fails_closed(self):
        got = evaluate(
            _proposal(role="Register", location_id=5, assignment_stations=("GHOST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[],
                               station_location={"5:REGISTER-1": 5}),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a legitimate same-store assignment still broadens under the canonical map.
    def test_same_store_assignment_still_broadens(self):
        permitted = [_duty("cashiering"),
                     _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")]
        got = evaluate(
            _proposal(role="Barista", location_id=5, assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(permitted, station_id="ST-1")],
                               station_location={"ST-1": 5}),
        )
        self.assertEqual(_minor_result(got).result, "PASS")


class DutyClassification(unittest.TestCase):
    """spec: F10.ac15 — the auditable mapping distinguishes permitted coffee equipment from restricted."""

    # spec: F10.ac15 — permitted coffee/cashier duties classify PERMITTED with a CFR citation.
    def test_permitted_duties_cite_570_34(self):
        for code in ("cashiering", "bagging_carryout"):
            verdict, cite = classify_duty(DutyFact(TENANT, 5, "ST-1", code, None,
                                                   date(2026, 1, 1), None, "x"))
            self.assertEqual(verdict, "PERMITTED")
            self.assertIn("570.34", cite)

    # spec: F10.ac15 — a power food grinder classifies RESTRICTED citing 570.33.
    def test_restricted_duty_cites_570_33(self):
        verdict, cite = classify_duty(DutyFact(TENANT, 5, "ST-1", "power_food_grinder", None,
                                               date(2026, 1, 1), None, "x"))
        self.assertEqual(verdict, "RESTRICTED")
        self.assertIn("570.33", cite)

    # spec: F10.ac15 — an unrecognized duty/device stays UNKNOWN (never silently permitted).
    def test_unknown_duty_is_unknown(self):
        verdict, _ = classify_duty(DutyFact(TENANT, 5, "ST-1", "operate_espresso_machine", None,
                                            date(2026, 1, 1), None, "x"))
        self.assertEqual(verdict, "UNKNOWN")


class Bug094Precedence(unittest.TestCase):
    """spec: F10.ac15 — BUG-094: inconsistent evidence must never erase a known denial or over-broaden.

    A known restricted/unresolved duty cannot be overridden by a missing station, an empty record, a
    contradictory (conflicting) record, or a permitted device label on a restricted/unknown operation;
    the evidence path broadens only for a complete, consistent, non-empty, fully-permitted assignment;
    and a separate custom role-eligibility rule keeps its allow-list semantics.
    """

    # spec: F10.ac15 — restricted station A + missing station B must FAIL (known denial retained).
    def test_restricted_station_plus_missing_station_retains_denial(self):
        restricted = _evidence([_duty("power_food_grinder")], station_id="ST-1")
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1", "ST-2")),
            snapshot=_snapshot([_rule()], station_duties=[restricted]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a complete record with NO duties must not grant a blocked role.
    def test_complete_empty_record_does_not_grant_blocked_role(self):
        empty = _evidence([], station_id="ST-1")
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[empty]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a RESTRICTED operation is not rescued by a permitted device label.
    def test_restricted_operation_with_permitted_device_fails(self):
        duty = [_duty("power_food_grinder", device_class="automatic_coffee_machine")]
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(duty)]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — an UNKNOWN operation is not rescued by a permitted device label.
    def test_unknown_operation_with_permitted_device_fails(self):
        duty = [_duty("mystery_operation", device_class="automatic_coffee_machine")]
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(duty)]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — conflicting records for one station retain a known restricted duty (FAIL).
    def test_conflicting_records_retain_known_denial(self):
        a = _evidence([_duty("cashiering")], station_id="ST-1")
        b = _evidence([_duty("power_food_grinder")], station_id="ST-1")
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[a, b]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a SEPARATE custom role-eligibility rule is NOT overridden by duty evidence.
    def test_generic_role_rule_keeps_allow_list(self):
        generic = _rule(rule_id="CO-ROLE-POLICY", jurisdiction="NY-STATE",
                        applies_age_min=None, applies_age_max=None, value_text="Register")
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([generic], station_duties=[_evidence([_duty("cashiering")])]),
        )
        row = [r for r in got.results if r.rule_id == "CO-ROLE-POLICY"]
        self.assertEqual([r.result for r in row], ["FAIL"])


class Bug095OperationDeviceAndIncomplete(unittest.TestCase):
    """spec: F10.ac15 — BUG-095: operations/devices are separate vocabularies; incomplete negatives bind.

    An equipment operation needs a known compatible reviewed device; a device identifier in the
    operation field authorizes nothing; and a known restriction in an active, scoped — though
    incomplete — record stays binding, while only complete consistent non-empty evidence broadens.
    """

    # spec: F10.ac15 — an equipment operation with no device classification cannot permit a blocked role.
    def test_equipment_operation_without_device_fails(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("operate_coffee_equipment")])]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a device identifier placed in the operation field authorizes nothing.
    def test_device_token_in_operation_field_fails(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("automatic_coffee_machine")])]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a device on a non-equipment operation is an incompatible field (not permitted).
    def test_device_on_non_equipment_operation_fails(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()],
                               station_duties=[_evidence([_duty("cashiering", device_class="automatic_coffee_machine")])]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — a known restriction in an ACTIVE but INCOMPLETE record stays binding (FAIL).
    def test_active_incomplete_restriction_is_preserved(self):
        incomplete = _evidence([_duty("power_food_grinder")], complete=False)
        got = evaluate(
            _proposal(role="Register", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[incomplete]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — an incomplete permitted record does not broaden a blocked role (no denial, no grant).
    def test_incomplete_permitted_record_does_not_broaden(self):
        incomplete = _evidence([_duty("cashiering")], complete=False)
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[incomplete]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")

    # spec: F10.ac15 — the supported complete operation+device pair still permits a blocked role.
    def test_supported_operation_device_pair_permits(self):
        duties = [_duty("cashiering"),
                  _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")]
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence(duties)]),
        )
        self.assertEqual(_minor_result(got).result, "PASS")

    # spec: F10.ac15 — an equipment operation with an incompatible restricted device fails.
    def test_equipment_operation_with_incompatible_device_fails(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()],
                               station_duties=[_evidence([_duty("operate_coffee_equipment",
                                                                device_class="power_food_grinder")])]),
        )
        self.assertEqual(_minor_result(got).result, "FAIL")


class StaysVerify(unittest.TestCase):
    """spec: F19.ac4 — implementing the duty contract does not promote the rule."""

    # spec: F19.ac4 — the engine evaluates duty evidence but the result's verification_status is VERIFY,
    # and a PASS from synthetic evidence does not claim legal accuracy.
    def test_duty_pass_does_not_claim_legal_accuracy(self):
        got = evaluate(
            _proposal(role="Barista", assignment_stations=("ST-1",)),
            snapshot=_snapshot([_rule()], station_duties=[_evidence([_duty("cashiering")])]),
        )
        self.assertEqual(_minor_result(got).result, "PASS")
        self.assertEqual(_minor_result(got).verification_status, "VERIFY")
        self.assertFalse(got.claims_legal_accuracy)


MINOR_EMP = EmployeeInput(
    1001, "Barista", 3, 5, True, False, False, False, Decimal("16"), "open", 0, 40,
    date(2011, 4, 21), True, "cal", "", False,
)
STATIONS_L5 = (
    StationInput("5:ESPRESSO-1", 5, "espresso", "Barista"),
    StationInput("5:ESPRESSO-2", 5, "espresso", "Barista"),
)


def _solver_inputs(stations=STATIONS_L5):
    # The adapter only reads employees, stations and target_window; the rest is inert.
    return SolverInputs((), tuple(stations), (), (), (), (), (), None, (MINOR_EMP,), (), None,
                        (SHIFT_DAY, SHIFT_DAY), "tax", frozenset(), frozenset(), frozenset())


def _solver_snapshot(station_duties):
    return Snapshot(
        tenant_id=TENANT, timezone="America/New_York", jurisdictions=("NY-STATE", "NYC"),
        employer_flags={"fww_covered": False}, employee=_minor(), rules=(_rule(),), waivers=(),
        days={SHIFT_DAY: DayFacts(True, True)}, labor_days={2026: date(2026, 9, 7)},
        wage_floor=Decimal("17"), station_duties=tuple(station_duties), equipment_catalog=TEST_CATALOG,
    )


class SolverCandidatePath(unittest.TestCase):
    """spec: F10.ac15 — the CP-SAT candidate path consults duty evidence at the role's stations.

    A candidate is assigned to a (location, time, role) slot, not a concrete station, so the minor
    rule is evaluated against ALL stations the role could occupy at that location: it denies when any
    carries complete restricted/unknown evidence and keeps the conservative allow-list when evidence
    is absent, and never broadens unless every candidate station is proven permitted.
    """

    def _verdict(self, station_duties, *, stations=STATIONS_L5, location_id=5):
        with patch.object(constraints, "load_snapshot", lambda proposal, *, dsn=None: _solver_snapshot(station_duties)):
            adapter = constraints.legality_from_compliance("dsn", _solver_inputs(stations), tenant_id=TENANT)
            return adapter(MINOR_EMP, ShiftSlot(location_id, SHIFT_DAY, Decimal("8"), Decimal("12")))

    # spec: F10.ac15 — every role-station proven permitted lets the covered minor be scheduled.
    def test_all_stations_permitted_allows_candidate(self):
        duties = [_duty("cashiering"), _duty("operate_coffee_equipment", device_class="automatic_coffee_machine")]
        evidence = [_evidence(duties, station_id="5:ESPRESSO-1"), _evidence(duties, station_id="5:ESPRESSO-2")]
        verdict = self._verdict(evidence)
        self.assertNotIn("FED-MINOR-1415-OCCUPATION", {rule_id for rule_id, _ in verdict.binding})

    # spec: F10.ac15 — a restricted duty at one role-station excludes the covered minor and binds.
    def test_restricted_station_excludes_candidate(self):
        safe = _evidence([_duty("cashiering")], station_id="5:ESPRESSO-1")
        unsafe = _evidence([_duty("power_food_grinder")], station_id="5:ESPRESSO-2")
        verdict = self._verdict([safe, unsafe])
        self.assertFalse(verdict.allowed)
        self.assertIn("FED-MINOR-1415-OCCUPATION", {rule_id for rule_id, _ in verdict.binding})

    # spec: F10.ac15 — with no station evidence the conservative role-title list still excludes Barista.
    def test_absent_evidence_keeps_conservative_exclusion(self):
        verdict = self._verdict([])
        self.assertFalse(verdict.allowed)
        self.assertIn("FED-MINOR-1415-OCCUPATION", {rule_id for rule_id, _ in verdict.binding})

    # spec: F10.ac15 — evidence at another location does not clear the candidate (per-store isolation).
    def test_cross_location_evidence_does_not_clear(self):
        elsewhere = _evidence([_duty("cashiering")], station_id="5:ESPRESSO-1", location_id=6)
        verdict = self._verdict([elsewhere])
        self.assertFalse(verdict.allowed)

    # spec: F10.ac15 — the snapshot (with its duty evidence) is read once per employee, not per slot (no N+1).
    def test_one_snapshot_read_per_employee(self):
        calls = []

        def loader(proposal, *, dsn=None):
            calls.append(proposal.employee_id)
            return _solver_snapshot([])

        with patch.object(constraints, "load_snapshot", side_effect=loader):
            adapter = constraints.legality_from_compliance("dsn", _solver_inputs(), tenant_id=TENANT)
            adapter(MINOR_EMP, ShiftSlot(5, SHIFT_DAY, Decimal("8"), Decimal("12")))
            adapter(MINOR_EMP, ShiftSlot(5, SHIFT_DAY, Decimal("13"), Decimal("17")))
        self.assertEqual(calls, [1001])


if __name__ == "__main__":
    unittest.main()
