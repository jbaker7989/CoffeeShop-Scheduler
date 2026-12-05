"""CS-021 workbook guard. For DB parity, set DATABASE_URL after migrate, ETL, and seed."""
from __future__ import annotations

import os
import unittest
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import load_workbook

WORKBOOK = Path(__file__).resolve().parents[2] / "data" / "coffee_shop_labor_rules.xlsx"
CLOSED_STATUSES = {"VERIFIED", "ASSUMPTION", "OUT_OF_SCOPE"}
STATUSES = CLOSED_STATUSES | {"VERIFY"}
ASSUMPTIONS = {
    "NYC-FWW-CHANGE-PREMIUM",
    "NYC-FWW-CLOPEN",
    "NY-TIPCREDIT-EXCLUDED",
    # Held as ASSUMPTION pending a statute-accuracy fix (see BUG-097 / BUG-098):
    # the modeled value appears to contradict the cited source, so it is not
    # promoted to VERIFIED until the underlying rule is corrected.
    "NY-CALLIN-HOSP",
    "FED-MINOR-1415-OCCUPATION",
}
REVIEWED_IDS = ASSUMPTIONS | {
    "NY-SPREAD-10H",
    "NY-MEAL-EARLY-LATE-START",
    "NY-MEAL-EVENING",
    "NY-CALLIN-HOSP",
    "FED-MINOR-1415-OCCUPATION",
    "NYC-ESSTA-NO-REPLACE",
    "NYC-FPC-COVERAGE",
}
DATABASE_URL = os.getenv("DATABASE_URL")


def workbook_rules():
    workbook = load_workbook(WORKBOOK, read_only=True)
    try:
        headers, *rows = workbook["Labor_Rules"].values
        return [dict(zip(headers, row, strict=True)) for row in rows]
    finally:
        workbook.close()


def iso_date(value):
    # openpyxl decodes legacy Excel dates as midnight datetimes.
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        value = value.date().isoformat()
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return parsed


# spec: F19 — verification statuses, source provenance, and preserved rule values.
class RuleVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = workbook_rules()

    def test_no_verify_rows_remain(self):
        unresolved = [row["rule_id"] for row in self.rows if row["verification_status"] not in CLOSED_STATUSES]
        self.assertEqual([], unresolved)

    def assert_verified_source(self, row, today):
        self.assertTrue((row["source_citation"] or "").strip())
        self.assertRegex(row["source_url"] or "", r"^https?://[^/\s]+")
        self.assertLessEqual(iso_date(row["verified_on"]), today)

    def test_verified_rows_have_resolving_source(self):
        today = date.today()
        for row in self.rows:
            if row["verification_status"] == "VERIFIED":
                with self.subTest(rule_id=row["rule_id"]):
                    self.assert_verified_source(row, today)

    def test_assumption_rows_have_rationale(self):
        for row in self.rows:
            if row["verification_status"] in {"ASSUMPTION", "OUT_OF_SCOPE"}:
                with self.subTest(rule_id=row["rule_id"]):
                    self.assertTrue((row["notes"] or "").strip())
                    self.assertTrue((row["source_citation"] or "").strip())

    def assert_canonical_status(self, status):
        self.assertIsInstance(status, str)
        self.assertIn(status.strip().upper(), STATUSES)
        self.assertEqual(status.strip().upper(), status)

    def test_status_vocabulary_closed(self):
        for row in self.rows:
            with self.subTest(rule_id=row["rule_id"]):
                self.assert_canonical_status(row["verification_status"])

    def test_expected_ten_rows_changed(self):
        self.assertLessEqual(REVIEWED_IDS, {row["rule_id"] for row in self.rows})
        for row in self.rows:
            rule_id = row["rule_id"]
            if rule_id in REVIEWED_IDS:
                with self.subTest(rule_id=rule_id):
                    expected = "ASSUMPTION" if rule_id in ASSUMPTIONS else "VERIFIED"
                    self.assertEqual(expected, row["verification_status"])
                    if expected == "VERIFIED":
                        self.assertEqual(date(2026, 12, 4), iso_date(row["verified_on"]))

    def test_known_numeric_values_unchanged(self):
        expected = {
            "NY-SPREAD-10H": ("TRIGGER_WHEN_GT", 10, "HOURS"),
            "NY-MEAL-EARLY-LATE-START": (">=", 45, "MINUTES"),
            "NY-MEAL-EVENING": (">=", 20, "MINUTES"),
            "NY-CALLIN-HOSP": (">=", 3, "HOURS"),
            "NYC-FWW-CLOPEN": (">=", 11, "HOURS"),
            "NYC-FPC-COVERAGE": (">=", 1, "HEADCOUNT"),
        }
        self.assertLessEqual(expected.keys(), {row["rule_id"] for row in self.rows})
        for row in self.rows:
            rule_id = row["rule_id"]
            if rule_id in expected:
                with self.subTest(rule_id=rule_id):
                    self.assertEqual(expected[rule_id], (row["operator"], row["value_num"], row["unit"]))

    def test_invalid_verification_metadata_is_rejected(self):
        today = date(2026, 12, 4)
        valid = {
            "source_citation": "NY Labor Law § 162(3)",
            "source_url": "https://www.nysenate.gov/legislation/laws/LAB/162",
            "verified_on": today.isoformat(),
        }
        for change, error in (
            ({"source_url": "dol.ny.gov/example"}, AssertionError),
            ({"verified_on": "2026-13-40"}, ValueError),
            ({"verified_on": (today + timedelta(days=1)).isoformat()}, AssertionError),
        ):
            with self.subTest(change=change), self.assertRaises(error):
                self.assert_verified_source(valid | change, today)
        with self.assertRaises(AssertionError):
            self.assert_canonical_status(" verified ")

    def warn_about_expired_verified(self, rows, today):
        for row in rows:
            end = row["effective_to"]
            if row["verification_status"] == "VERIFIED" and end and iso_date(end) < today:
                warnings.warn(f'{row["rule_id"]} is VERIFIED but expired on {iso_date(end)}', stacklevel=2)

    def test_expired_verified_rows_warn(self):
        today = date.today()
        self.warn_about_expired_verified(self.rows, today)
        expired = {
            "rule_id": "EXPIRED",
            "verification_status": "VERIFIED",
            "effective_to": (today - timedelta(days=1)).isoformat(),
        }
        with self.assertWarnsRegex(UserWarning, "EXPIRED is VERIFIED but expired"):
            self.warn_about_expired_verified([expired], today)


@unittest.skipUnless(DATABASE_URL, "DATABASE_URL is required for seeded DB parity")
class RuleVerificationDatabaseTests(unittest.TestCase):
    def test_db_rules_match_workbook_status(self):
        import psycopg

        expected = {
            (row["rule_id"], iso_date(row["effective_from"])): row["verification_status"]
            for row in workbook_rules()
        }
        with psycopg.connect(DATABASE_URL) as conn:
            for relation, query in (
                (
                    "labor_rules",
                    """
                    SELECT r.rule_id, r.effective_from, r.verification_status
                    FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
                    WHERE t.slug = 'maven-demo' AND r.deleted_at IS NULL
                    """,
                ),
                (
                    "labor_rule_templates",
                    """
                    SELECT rule_id, effective_from, verification_status
                    FROM labor_rule_templates WHERE jurisdiction = 'NY-STATE+NYC'
                    """,
                ),
            ):
                with self.subTest(relation=relation):
                    actual = {(rule_id, start): status for rule_id, start, status in conn.execute(query)}
                    self.assertEqual(expected, actual)
                    self.assertEqual([], [key for key, status in actual.items() if status == "VERIFY"])
