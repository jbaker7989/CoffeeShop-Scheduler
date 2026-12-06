"""CS-021j — approved, effective-dated equipment classification catalog (offline).

Covers the pure resolver (`compliance.equipment_catalog`) and its wiring into the
`FED-MINOR-1415-OCCUPATION` duty verdict. Every catalog record here is a SYNTHETIC test fixture:
its approval reference says so, and no device classification is approved for production. The rule
stays VERIFY (F19.ac4). See docs/sdd-cs021j.md.

Run: python3 -m pytest test/test_cs021j_equipment_catalog.py -q
"""

import inspect
import sys
import unittest
from dataclasses import fields, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coffee-scheduler"))

from compliance import engine  # noqa: E402
from compliance.engine import (  # noqa: E402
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
from compliance.equipment_catalog import (  # noqa: E402
    EquipmentClassification,
    normalize_equipment_key,
    resolve_equipment,
)

NY = ZoneInfo("America/New_York")
TENANT = "00000000-0000-0000-0000-000000000001"
SHIFT_DAY = date(2026, 11, 18)
RULE = "FED-MINOR-1415-OCCUPATION"
ECFR_34 = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
           "subpart-C/section-570.34")
ECFR_33 = ("https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/"
           "subpart-C/section-570.33")


def _record(key="automatic_coffee_machine", **kwargs):
    base = dict(
        tenant_id=TENANT, classification_id=f"fixture-{key}", equipment_key=key,
        operation_code="operate_coffee_equipment", classification="PERMITTED",
        cfr_citation="29 CFR 570.34(i)", source_url=ECFR_34,
        approval_reference="TEST-FIXTURE-NOT-APPROVED", approved_on=date(2026, 1, 1),
        effective_from=date(2026, 1, 1), effective_to=None,
    )
    base.update(kwargs)
    return EquipmentClassification(**base)


def _restricted(key="food_processor", **kwargs):
    base = dict(operation_code="power_food_grinder", classification="RESTRICTED",
                cfr_citation="29 CFR 570.33(e)", source_url=ECFR_33)
    base.update(kwargs)
    return _record(key, **base)


def _rule():
    return Rule(
        rule_id=RULE, jurisdiction="US-FED", enforcement="HARD",
        applies_age_min=14, applies_age_max=15, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="role_eligibility", operator=None, value_num=None, value_text="Register",
        unit="ROLE", consequence="Block ineligible roles", waivable_by_consent=False,
        waiver_doc_required=False, priority=90, effective_from=date(2026, 1, 1),
        effective_to=None, verification_status="VERIFY",
    )


def _duty(duty_code, device_class=None):
    return DutyFact(
        tenant_id=TENANT, location_id=5, station_id="ST-1", duty_code=duty_code,
        device_class=device_class, valid_from=date(2026, 1, 1), valid_to=None,
        provenance="ops-duty-sheet (synthetic)",
    )


def _snapshot(duties, catalog):
    evidence = StationDutyEvidence(
        tenant_id=TENANT, location_id=5, station_id="ST-1", duties=tuple(duties), complete=True,
        valid_from=date(2026, 1, 1), valid_to=None, provenance="ops-duty-sheet (synthetic)",
    )
    return Snapshot(
        tenant_id=TENANT, timezone="America/New_York", jurisdictions=("NY-STATE", "NYC"),
        employer_flags={"fww_covered": False},
        employee=Employee(1001, date(2011, 4, 21), Decimal("16"), True, False, False),
        rules=(_rule(),), waivers=(),
        days={SHIFT_DAY + timedelta(days=n): DayFacts(True, True) for n in (-1, 0, 1)},
        labor_days={2026: date(2026, 9, 7)}, wage_floor=Decimal("17"),
        station_duties=(evidence,), equipment_catalog=tuple(catalog),
    )


def _proposal(day=SHIFT_DAY):
    start = datetime(day.year, day.month, day.day, 9, 0, tzinfo=NY)
    return Proposal(
        tenant_id=TENANT, location_id=5, employee_id=1001, role="Barista",
        start_at=start, end_at=start + timedelta(hours=4), breaks=[],
        week_start=day - timedelta(days=day.weekday()), week_shifts=[], week_complete=True,
        crew=None, crew_complete=False, assignment_stations=("ST-1",),
    )


def _verdict(duties, catalog, day=SHIFT_DAY):
    evaluation = evaluate(_proposal(day), snapshot=_snapshot(duties, catalog))
    rows = [r for r in evaluation.results if r.rule_id == RULE]
    assert len(rows) == 1, rows
    return rows[0], evaluation


COFFEE = [_duty("cashiering"), _duty("operate_coffee_equipment", "automatic_coffee_machine")]


class ApprovedResolution(unittest.TestCase):
    # spec: F19.ac28 — an approved permitted record resolves with its full provenance.
    def test_permitted_record_resolves_with_provenance(self):
        record = _record()
        got = resolve_equipment([record], "automatic_coffee_machine", SHIFT_DAY)
        self.assertEqual("APPROVED", got.status)
        self.assertEqual("PERMITTED", got.classification)
        self.assertEqual("29 CFR 570.34(i)", got.record.cfr_citation)
        self.assertEqual(ECFR_34, got.record.source_url)
        self.assertEqual("TEST-FIXTURE-NOT-APPROVED", got.record.approval_reference)

    # spec: F19.ac28 — an approved prohibited record resolves RESTRICTED with its §570.33 citation.
    def test_restricted_record_resolves(self):
        got = resolve_equipment([_record(), _restricted()], "food_processor", SHIFT_DAY)
        self.assertEqual(("APPROVED", "RESTRICTED"), (got.status, got.classification))
        self.assertEqual("29 CFR 570.33(e)", got.record.cfr_citation)

    # spec: F19.ac28 — a corrected record replaces the closed one on its start date, keeping history.
    def test_new_version_governs_after_closed_version(self):
        old = _record(effective_to=date(2026, 6, 1), classification_id="v1")
        new = _restricted("automatic_coffee_machine", classification_id="v2",
                          effective_from=date(2026, 6, 1))
        self.assertEqual("PERMITTED", resolve_equipment([old, new], "automatic_coffee_machine",
                                                        date(2026, 5, 31)).classification)
        got = resolve_equipment([old, new], "automatic_coffee_machine", date(2026, 6, 1))
        self.assertEqual(("RESTRICTED", "v2"), (got.classification, got.record.classification_id))


class FailClosedResolution(unittest.TestCase):
    def _unknown(self, catalog, key="automatic_coffee_machine", day=SHIFT_DAY):
        got = resolve_equipment(catalog, key, day)
        self.assertEqual("UNKNOWN", got.status)
        self.assertEqual("UNKNOWN", got.classification)
        self.assertIsNone(got.record)
        return got.reason

    # spec: F19.ac29 — a key with no record is unknown.
    def test_unknown_key(self):
        self.assertEqual("unknown_key", self._unknown([_record()], "espresso_machine"))

    # spec: F19.ac29 — an empty catalog (the shipped state) resolves every device to UNKNOWN.
    def test_empty_catalog(self):
        self.assertEqual("unknown_key", self._unknown([]))

    # spec: F19.ac29 — an expired record is not in force.
    def test_expired_record(self):
        self.assertEqual("not_in_force", self._unknown([_record(effective_to=date(2026, 11, 1))]))

    # spec: F19.ac29 — a future-only record is not in force.
    def test_future_only_record(self):
        self.assertEqual("not_in_force", self._unknown([_record(effective_from=date(2027, 1, 1))]))

    # spec: F19.ac29 — overlapping in-force records conflict, even when they agree on the class.
    def test_conflicting_records(self):
        catalog = [_record(classification_id="a"), _record(classification_id="b")]
        self.assertEqual("conflicting", self._unknown(catalog))
        catalog = [_record(classification_id="a"),
                   _restricted("automatic_coffee_machine", classification_id="b")]
        self.assertEqual("conflicting", self._unknown(catalog))

    # spec: F19.ac29 — any malformed record for the key fails closed, even beside a valid one.
    def test_malformed_records_fail_closed(self):
        bad = {
            "class": dict(classification="ALLOWED"),
            "class_citation_mismatch": dict(cfr_citation="29 CFR 570.33(e)"),
            "restricted_with_570_34": dict(classification="RESTRICTED"),
            "citation_shape": dict(cfr_citation="570.34(i)"),
            "blank_approval": dict(approval_reference="   "),
            "none_approval": dict(approval_reference=None),
            "http_source": dict(source_url=ECFR_34.replace("https://", "http://")),
            "untrusted_host": dict(source_url="https://example.com/570.34"),
            "lookalike_host": dict(source_url="https://www.ecfr.gov.evil.example/570.34"),
            "reversed_dates": dict(effective_to=date(2025, 12, 31)),
            "empty_period": dict(effective_to=date(2026, 1, 1)),
            "missing_start": dict(effective_from=None),
            "operation_shape": dict(operation_code="Operate Coffee"),
            "approved_on_missing": dict(approved_on=None),
            "stored_key_not_normalized": dict(equipment_key=" Automatic_Coffee_Machine "),
        }
        for label, change in bad.items():
            with self.subTest(label):
                catalog = [_record(classification_id="bad", **change)]
                self.assertEqual("malformed_record", self._unknown(catalog))
        good_and_bad = [_record(classification_id="ok", effective_to=date(2026, 6, 1)),
                        _record(classification_id="bad", effective_from=date(2026, 6, 1),
                                classification="ALLOWED")]
        self.assertEqual("malformed_record", self._unknown(good_and_bad, day=date(2026, 2, 1)))

    # spec: F19.ac29 — a malformed record for ANOTHER key does not poison an unrelated lookup.
    def test_malformed_other_key_is_isolated(self):
        catalog = [_record(), _record("food_processor", classification="ALLOWED")]
        self.assertEqual("APPROVED", resolve_equipment(catalog, "automatic_coffee_machine",
                                                       SHIFT_DAY).status)


class CodexHardening(unittest.TestCase):
    """Regressions for the CS-021j validation findings (normalization, malformed rows, citations)."""

    # spec: F19.ac31 — Unicode compatibility letters never casefold into an approved ASCII key.
    def test_compatibility_characters_do_not_fold_to_ascii_key(self):
        for raw in ("\u212aettle", "\u212aETTLE", "automatic_coffee_machine\u212a",
                    "\uff41utomatic_coffee_machine", "automatic_coffee_mach\u0130ne",
                    "automatic_coffee_machine\u3000", "\u00a0automatic_coffee_machine"):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_equipment_key(raw))
        catalog = [_record("kettle")]
        got = resolve_equipment(catalog, "\u212aettle", SHIFT_DAY)
        self.assertEqual(("UNKNOWN", "malformed_key"), (got.status, got.reason))
        self.assertEqual("APPROVED", resolve_equipment(catalog, "Kettle", SHIFT_DAY).status)
        self.assertEqual("UNKNOWN", classify_duty(
            _duty("operate_coffee_equipment", "\u212aettle"), catalog, SHIFT_DAY)[0])

    def _malformed(self, catalog, key="automatic_coffee_machine", day=SHIFT_DAY):
        got = resolve_equipment(catalog, key, day)
        self.assertEqual(("UNKNOWN", "malformed_record", None), (got.status, got.reason, got.record))

    # spec: F19.ac29 — malformed in-memory rows resolve UNKNOWN with a typed reason, never raise.
    def test_malformed_row_types_and_fields_fail_closed(self):
        valid = _record()
        when = datetime(2026, 1, 1, 9, 0)
        field_cases = {
            "unhashable_class": dict(classification=["PERMITTED"]),
            "bytes_citation": dict(cfr_citation=b"29 CFR 570.34(i)"),
            "int_source": dict(source_url=7),
            "bytes_source": dict(source_url=b"https://www.ecfr.gov/x"),
            "int_operation": dict(operation_code=5),
            "string_start": dict(effective_from="2026-01-01"),
            "string_end": dict(effective_to="2027-01-01"),
            "string_approved_on": dict(approved_on="2026-01-01"),
            "datetime_start": dict(effective_from=when),
            "datetime_end": dict(effective_to=when + timedelta(days=400)),
            "datetime_approved_on": dict(approved_on=when),
            "int_end": dict(effective_to=20270101),
            "tenant_none": dict(tenant_id=None),
            "classification_id_int": dict(classification_id=3),
        }
        for label, change in field_cases.items():
            with self.subTest(label):
                bad = _record(**{"classification_id": "bad", **change})
                self._malformed([bad])
                self._malformed([valid, bad])
                self._malformed([bad, valid])
        self.assertEqual("UNKNOWN", classify_duty(
            _duty("operate_coffee_equipment", "automatic_coffee_machine"),
            [valid, _record(classification_id="bad", effective_to="2027-01-01")], SHIFT_DAY)[0])

    # spec: F19.ac29 — a row that is not a classification record (or has no readable key) poisons
    # every lookup, because the key it was meant to describe cannot be ruled out.
    def test_non_record_rows_fail_closed(self):
        valid = _record()
        rows = {
            "none": None,
            "dict": {f.name: getattr(valid, f.name) for f in fields(valid)},
            "tuple": tuple(getattr(valid, f.name) for f in fields(valid)),
            "string": "automatic_coffee_machine",
            "object": object(),
            "key_none": _record(classification_id="bad", equipment_key=None),
            "key_int": _record(classification_id="bad", equipment_key=1),
            "key_unicode": _record(classification_id="bad", equipment_key="automatic_coffee_mach\u0130ne"),
        }
        for label, row in rows.items():
            with self.subTest(label):
                self._malformed([valid, row])
                self._malformed([row, valid])
        for catalog in (None, 7, [valid, [valid]]):
            with self.subTest(catalog=type(catalog).__name__):
                self._malformed(catalog)

    # spec: F19.ac30 — a datetime or string shift date is not a calendar date and fails closed.
    def test_non_date_shift_day_fails_closed(self):
        for on in (datetime(2026, 11, 18, 10, 0), "2026-11-18", 20261118):
            with self.subTest(on=on):
                got = resolve_equipment([_record()], "automatic_coffee_machine", on)
                self.assertEqual(("UNKNOWN", "not_in_force"), (got.status, got.reason))

    # spec: F19.ac29 — approval references that are blank across any ASCII whitespace are malformed.
    def test_whitespace_only_approval_rejected(self):
        for approval in (" ", "\t", "\n", "\r\n", " \t\n ", "\x0b", "\x0c", "\u00a0", "\u3000",
                         "A-1\n", "\tA-1", "A" * 121, ""):
            with self.subTest(approval=approval):
                self._malformed([_record(approval_reference=approval)])
        self.assertEqual("APPROVED", resolve_equipment(
            [_record(approval_reference="A" * 120)], "automatic_coffee_machine", SHIFT_DAY).status)

    # spec: F19.ac29 — only the reviewed equipment paragraphs §570.34(i) and §570.33(e) are accepted;
    # a broad unrelated exception such as office work (§570.34(a)) cannot clear a device.
    def test_unrelated_paragraphs_cannot_classify_a_device(self):
        for citation in ("29 CFR 570.34(a)", "29 CFR 570.34(c)", "29 CFR 570.34(g)", "29 CFR 570.34(h)",
                         "29 CFR 570.34(j)", "29 CFR 570.34(z)"):
            with self.subTest(citation=citation):
                self._malformed([_record(cfr_citation=citation)])
                self.assertEqual("FAIL", _verdict(COFFEE, [_record(cfr_citation=citation)],
                                                  SHIFT_DAY)[0].result)
        for citation in ("29 CFR 570.33(a)", "29 CFR 570.33(c)", "29 CFR 570.33(h)"):
            with self.subTest(citation=citation):
                self._malformed([_restricted(cfr_citation=citation)], key="food_processor")
        self.assertEqual("APPROVED", resolve_equipment([_record()], "automatic_coffee_machine",
                                                       SHIFT_DAY).status)
        self.assertEqual("APPROVED", resolve_equipment([_restricted()], "food_processor",
                                                       SHIFT_DAY).status)


# Codex independent-validation regressions (second pass): a None field and control characters in a
# source URL each let a malformed record resolve APPROVED / PERMITTED.
CONTROL_URLS = {
    "unit_separator_in_path": ECFR_34 + "\x1f",
    "unit_separator_mid_path": ECFR_34.replace("/part-570/", "/part-570/\x1f"),
    "leading_c0_control": "\x01" + ECFR_34,
    "leading_unit_separator": "\x1f" + ECFR_34,
    "nul_in_path": ECFR_34 + "\x00",
    "delete_in_path": ECFR_34 + "\x7f",
    "escape_in_path": ECFR_34 + "\x1b[0m",
    "tab_in_path": ECFR_34.replace("/part-570/", "/part-570/\t"),
    "newline_in_path": ECFR_34.replace("/part-570/", "/part-570/\n"),
    "carriage_return_in_host": "https://www.ecfr\r.gov/current/title-29",
    "space_in_path": ECFR_34.replace("/part-570/", "/part 570/"),
    "c1_control_in_path": ECFR_34 + "\x85",
    "no_path": "https://www.ecfr.gov",
    "query_only": "https://www.ecfr.gov?x=1",
    "userinfo": "https://user@www.ecfr.gov/x",
    "port": "https://www.ecfr.gov:443/x",
    "uppercase_scheme": ECFR_34.replace("https://", "HTTPS://"),
    "uppercase_host": ECFR_34.replace("www.ecfr.gov", "WWW.ECFR.GOV"),
}


class CodexRevalidation(unittest.TestCase):
    def _malformed(self, catalog, key="automatic_coffee_machine", day=SHIFT_DAY):
        got = resolve_equipment(catalog, key, day)
        self.assertEqual(("UNKNOWN", "malformed_record", None), (got.status, got.reason, got.record))

    # spec: F19.ac29 — a record with operation_code=None (or any None field) is malformed: it never
    # approves, never raises, and poisons the lookup even beside a valid record.
    def test_none_fields_fail_closed(self):
        valid = _record()
        for name in ("operation_code", "classification", "cfr_citation", "source_url",
                     "approval_reference", "approved_on", "effective_from", "tenant_id",
                     "classification_id"):
            with self.subTest(field=name):
                bad = _record(**{"classification_id": "bad", name: None})
                self._malformed([bad])
                self._malformed([valid, bad])
                self._malformed([bad, valid])
                self.assertEqual("UNKNOWN", classify_duty(
                    _duty("operate_coffee_equipment", "automatic_coffee_machine"), [bad], SHIFT_DAY)[0])
                self.assertEqual("FAIL", _verdict(COFFEE, [bad])[0].result)
        none_op_restricted = _restricted(operation_code=None)
        self._malformed([none_op_restricted], key="food_processor")

    # spec: F19.ac29 — an operation_code that is not already canonical is malformed, not normalized.
    def test_operation_code_must_be_canonical_string(self):
        for op_code in (None, "", " operate_coffee_equipment", "OPERATE_COFFEE_EQUIPMENT",
                        "operate_coffee_equipment\n", "operate-coffee-equipment", b"operate_coffee_equipment"):
            with self.subTest(op_code=op_code):
                self._malformed([_record(classification_id="bad", operation_code=op_code)])

    # spec: F19.ac29 — control characters (C0, DEL, C1), whitespace inside a URL, a missing path,
    # userinfo, a port or a non-canonical scheme/host make the source URL malformed: never PERMITTED.
    def test_source_url_control_characters_fail_closed(self):
        valid = _record()
        for label, url in CONTROL_URLS.items():
            with self.subTest(label):
                bad = _record(classification_id="bad", source_url=url)
                self._malformed([bad])
                self._malformed([valid, bad])
                self.assertEqual("UNKNOWN", classify_duty(
                    _duty("operate_coffee_equipment", "automatic_coffee_machine"), [bad], SHIFT_DAY)[0])
                self.assertEqual("FAIL", _verdict(COFFEE, [bad])[0].result)
        for url in (ECFR_34, "https://www.dol.gov/agencies/whd/youthrules",
                    "https://www.federalregister.gov/d/2010-10403", "https://www.ecfr.gov/"):
            with self.subTest(ok=url):
                self.assertEqual("APPROVED", resolve_equipment(
                    [_record(source_url=url)], "automatic_coffee_machine", SHIFT_DAY).status)

    # spec: F19.ac34 — the runtime URL rule and the migration CHECK are the same pattern, so a value
    # the database accepts is exactly a value the resolver accepts.
    def test_source_url_rule_matches_migration_check(self):
        from compliance import equipment_catalog

        migration = (ROOT / "coffee-scheduler/db/migrations/versions/0057_cs021j_equipment_catalog.py").read_text()
        self.assertIn("SOURCE_URL_PATTERN", dir(equipment_catalog))
        self.assertIn(f"SOURCE_URL = r\"{equipment_catalog.SOURCE_URL_PATTERN.pattern}\"", migration)
        self.assertIn("CONSTRAINT minor_equipment_source_url_wellformed", migration)

    # spec: F19.ac36 — CS-021j references name its own migration 0057; 0056 is BUG-023's policy migration.
    def test_cs021j_references_name_migration_0057(self):
        sdd = (ROOT / "coffee-scheduler/docs/sdd-cs021c.md").read_text()
        gate = (ROOT / "coffee-scheduler/test/test_isolation_gate.py").read_text()
        self.assertIn("`minor_equipment_classifications` catalog (migration 0057)", sdd)
        self.assertNotIn("`minor_equipment_classifications` catalog (migration 0056)", sdd)
        self.assertIn("CS-021j tenant-scoped approved equipment catalog (0057)", gate)
        self.assertNotIn("CS-021j tenant-scoped approved equipment catalog (0056)", gate)


class EffectiveBoundaries(unittest.TestCase):
    # spec: F19.ac30 — effective_from is inclusive and effective_to is exclusive.
    def test_half_open_validity(self):
        record = _record(effective_from=date(2026, 3, 1), effective_to=date(2026, 4, 1))
        status = lambda d: resolve_equipment([record], "automatic_coffee_machine", d).status  # noqa: E731
        self.assertEqual("UNKNOWN", status(date(2026, 2, 28)))
        self.assertEqual("APPROVED", status(date(2026, 3, 1)))
        self.assertEqual("APPROVED", status(date(2026, 3, 31)))
        self.assertEqual("UNKNOWN", status(date(2026, 4, 1)))

    # spec: F19.ac30 — the engine resolves against the shift's venue-local date, not today.
    def test_engine_uses_shift_date(self):
        record = _record(effective_from=date(2026, 11, 18), effective_to=date(2026, 11, 19))
        self.assertEqual("PASS", _verdict(COFFEE, [record], date(2026, 11, 18))[0].result)
        self.assertEqual("FAIL", _verdict(COFFEE, [record], date(2026, 11, 19))[0].result)
        self.assertEqual("FAIL", _verdict(COFFEE, [record], date(2026, 11, 17))[0].result)

    # spec: F19.ac30 — a resolver call without a date fails closed instead of using "today".
    def test_missing_date_is_unknown(self):
        self.assertEqual("UNKNOWN", resolve_equipment([_record()], "automatic_coffee_machine", None).status)


class KeyNormalization(unittest.TestCase):
    # spec: F19.ac31 — surrounding whitespace and ASCII case fold to the stored key.
    def test_whitespace_and_case_match(self):
        for raw in (" automatic_coffee_machine", "AUTOMATIC_COFFEE_MACHINE\t", "Automatic_Coffee_Machine"):
            with self.subTest(raw=raw):
                self.assertEqual("automatic_coffee_machine", normalize_equipment_key(raw))
                self.assertEqual("APPROVED", resolve_equipment([_record()], raw, SHIFT_DAY).status)

    # spec: F19.ac31 — punctuation, spacing, aliases and look-alikes never match another device.
    def test_other_spellings_do_not_match(self):
        for raw in ("automatic-coffee-machine", "automatic coffee machine", "automatic.coffee.machine",
                    "automatic__coffee_machine", "_automatic_coffee_machine", "automatic_coffee_machines",
                    "automatic_coffee_machine;", "automаtic_coffee_machine", "espresso", "",
                    "   ", None, 7, "a" * 65):
            with self.subTest(raw=raw):
                self.assertEqual("UNKNOWN", resolve_equipment([_record()], raw, SHIFT_DAY).status)

    # spec: F19.ac31 — a malformed key is reported as malformed, not as an unknown device.
    def test_malformed_key_reason(self):
        self.assertIsNone(normalize_equipment_key("automatic-coffee-machine"))
        self.assertEqual("malformed_key",
                         resolve_equipment([_record()], "automatic-coffee-machine", SHIFT_DAY).reason)


class EngineUsesCatalog(unittest.TestCase):
    # spec: F19.ac32 — an approved permitted device for the reviewed operation clears the duty.
    def test_approved_permitted_device_passes(self):
        row, _ = _verdict(COFFEE, [_record()])
        self.assertEqual("PASS", row.result)
        self.assertEqual("VERIFY", row.verification_status)

    # spec: F19.ac32 — with no catalog record the same device is unknown: FAIL that binds.
    def test_empty_catalog_denies_device(self):
        row, evaluation = _verdict(COFFEE, [])
        self.assertEqual("FAIL", row.result)
        self.assertIn("unknown", row.reason)
        self.assertIn(RULE, {r.rule_id for r in evaluation.binding})

    # spec: F19.ac32 — an approved restricted device denies with its §570.33 citation.
    def test_approved_restricted_device_fails(self):
        catalog = [_restricted("automatic_coffee_machine", operation_code="operate_coffee_equipment")]
        row, _ = _verdict(COFFEE, catalog)
        self.assertEqual("FAIL", row.result)
        self.assertIn("570.33(e)", row.reason)

    # spec: F19.ac32 — a permitted device approved for a different operation does not clear.
    def test_device_for_other_operation_fails(self):
        row, _ = _verdict(COFFEE, [_record(operation_code="price_marking")])
        self.assertEqual("FAIL", row.result)

    # spec: F19.ac32 — conflicting, expired or malformed records for the device deny.
    def test_unusable_catalog_denies(self):
        for catalog in ([_record(classification_id="a"), _record(classification_id="b")],
                        [_record(effective_to=date(2026, 2, 1))],
                        [_record(approval_reference="")]):
            with self.subTest(catalog=catalog):
                self.assertEqual("FAIL", _verdict(COFFEE, catalog)[0].result)

    # spec: F19.ac32 — a whitespace/case variant of the stored device key on evidence still matches.
    def test_evidence_key_normalized(self):
        duties = [_duty("operate_coffee_equipment", " Automatic_Coffee_Machine ")]
        self.assertEqual("PASS", _verdict(duties, [_record()])[0].result)

    # spec: F19.ac32 — classify_duty resolves the device only through the supplied catalog and date.
    def test_classify_duty_needs_catalog(self):
        duty = _duty("operate_coffee_equipment", "automatic_coffee_machine")
        self.assertEqual("UNKNOWN", classify_duty(duty)[0])
        self.assertEqual("PERMITTED", classify_duty(duty, catalog=[_record()], on=SHIFT_DAY)[0])
        self.assertEqual("UNKNOWN", classify_duty(duty, catalog=[_record()], on=None)[0])

    # spec: F19.ac32 — the synthetic in-code device map is gone; no device is cleared without the catalog.
    def test_no_in_code_device_map(self):
        self.assertFalse(hasattr(engine, "DEVICES"))


class RequestCannotSupplyClassification(unittest.TestCase):
    # spec: F19.ac33 — Proposal, duty evidence and duty facts carry no classification/approval field.
    def test_no_authority_fields_on_request_types(self):
        forbidden = {"classification", "equipment_classification", "cfr_citation", "source_url",
                     "approval_reference", "approved_on", "equipment_catalog"}
        for cls in (Proposal, DutyFact, StationDutyEvidence):
            with self.subTest(cls=cls.__name__):
                self.assertFalse(forbidden & {f.name for f in fields(cls)})

    # spec: F19.ac33 — a device string that mimics a classification or approval does not resolve.
    def test_spoofed_device_strings_do_not_clear(self):
        for spoof in ("PERMITTED", "automatic_coffee_machine|PERMITTED", "29 CFR 570.34(i)",
                      "automatic_coffee_machine approved"):
            with self.subTest(spoof=spoof):
                duties = [_duty("operate_coffee_equipment", spoof)]
                self.assertEqual("FAIL", _verdict(duties, [_record()])[0].result)

    # spec: F19.ac33 — an attribute bolted onto a proposal is ignored by the verdict.
    def test_injected_proposal_attribute_is_ignored(self):
        proposal = _proposal()
        proposal.equipment_catalog = (_record(),)
        proposal.classification = "PERMITTED"
        evaluation = evaluate(proposal, snapshot=_snapshot(COFFEE, []))
        row = next(r for r in evaluation.results if r.rule_id == RULE)
        self.assertEqual("FAIL", row.result)

    # spec: F19.ac33 — the snapshot loader fills the catalog only from the database reader.
    def test_loader_reads_catalog_from_database(self):
        source = inspect.getsource(engine._read_snapshot)
        self.assertIn("equipment_catalog=_read_equipment_catalog(conn)", source)
        self.assertIn("FROM minor_equipment_classifications",
                      inspect.getsource(engine._read_equipment_catalog))
        self.assertEqual(["conn"], list(inspect.signature(engine._read_equipment_catalog).parameters))

    # spec: F19.ac33 — the snapshot field defaults empty, so a hand-built snapshot clears nothing.
    def test_snapshot_catalog_defaults_empty(self):
        snapshot = replace(_snapshot(COFFEE, [_record()]), equipment_catalog=())
        self.assertEqual((), Snapshot.__dataclass_fields__["equipment_catalog"].default)
        evaluation = evaluate(_proposal(), snapshot=snapshot)
        self.assertEqual("FAIL", next(r for r in evaluation.results if r.rule_id == RULE).result)


if __name__ == "__main__":
    unittest.main()
