"""CS-044 / F44 specifications for the Excel-to-Postgres loader.

Run with: python3 coffee-scheduler/test/test_etl_excel_to_postgres.py
Set DATABASE_URL to run the database integration test.
"""
import copy
import importlib.util
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

import psycopg
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
SCRIPT = ROOT / "scripts" / "etl_excel_to_postgres.py"


def load_etl():
    spec = importlib.util.spec_from_file_location("etl_excel_to_postgres", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_private_pii_workbook(path, rows):
    """Create textual PII cells without committing a PII fixture."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Staff_PII"
    sheet.append(["employee_id", "ssn", "zipcode-address"])
    for row in rows:
        sheet.append(row)
    workbook.save(path)


def snapshot_data_dir_with_private_pii(tmp_dir, pii_rows):
    """Expose the public fixture set plus a synthetic private workbook."""
    for source in DATA.glob("*.xlsx"):
        (tmp_dir / source.name).symlink_to(source)
    private_dir = tmp_dir / "private"
    private_dir.mkdir()
    write_private_pii_workbook(private_dir / "coffee_shop_staff_pii.xlsx", pii_rows)
    return tmp_dir


class ExcelToPostgresSpecifications(unittest.TestCase):
    # spec: F44.ac1
    def test_public_snapshot_covers_every_supported_table(self):
        etl = load_etl()
        snapshot = etl.read_snapshot(DATA, include_pii=False)
        self.assertNotIn("employee_pii", snapshot.tables)
        self.assertEqual(len(snapshot.tables["employees"]), 40)
        self.assertEqual(len(snapshot.tables["stores"]), 3)
        self.assertEqual(len(snapshot.tables["store_hours"]), 21)
        self.assertEqual(len(snapshot.tables["transactions"]), 149_116)
        self.assertEqual(len(snapshot.tables["weather_hourly"]), 9_231)
        self.assertEqual(len(snapshot.tables["weather_daily"]), 543)
        self.assertEqual(len(snapshot.tables["weather_codes"]), 28)

    # spec: F34.ac3 — business-assumption coverage rules load with an unbounded (always-in-effect)
    # validity, never NULL, so a fresh load matches migration 0002's backfill. The ONE approved
    # exception (F26.ac11) is the maven-demo COV-FPC LAW reference, which carries the finite demo
    # window [2026-01-01,). Every OTHER coverage row — including any other LAW reference — stays
    # unbounded.
    def test_coverage_rules_carry_unbounded_validity(self):
        etl = load_etl()
        snapshot = etl.read_snapshot(DATA, include_pii=False)
        coverage = snapshot.tables["coverage_rules"]
        self.assertTrue(coverage)
        for row in coverage:
            validity = row.get("validity")
            self.assertIsNotNone(validity, f"{row.get('rule_id')} has no validity")
            self.assertIsNone(validity.upper, f"{row.get('rule_id')} has a bounded upper")
            if row.get("rule_id") == "COV-FPC":
                # F26.ac11 canonical demo window: the approved COV-FPC row begins 2026-01-01.
                self.assertEqual(validity.lower, date(2026, 1, 1))
            else:
                self.assertIsNone(validity.lower, f"{row.get('rule_id')} unexpectedly bounded below")

    # spec: F26.ac11 — the finite demo window is scoped to the APPROVED row only. The exact COV-FPC
    # row on maven-demo is bounded; a DIFFERENT coverage rule_id (even an unrelated LAW reference) and
    # COV-FPC on any OTHER tenant stay unbounded.
    def test_demo_window_is_scoped_to_the_exact_approved_tenant_and_row(self):
        etl = load_etl()
        # Approved: maven-demo + COV-FPC.
        approved = etl.coverage_validity("COV-FPC", "maven-demo")
        self.assertEqual(approved.lower, date(2026, 1, 1))
        self.assertIsNone(approved.upper)
        # Unrelated LAW coverage row (different rule_id) on maven-demo: unbounded.
        other_law = etl.coverage_validity("COV-OTHER-LAW", "maven-demo")
        self.assertIsNone(other_law.lower)
        self.assertIsNone(other_law.upper)
        # The exact COV-FPC row loaded for a DIFFERENT tenant: unbounded (approval is maven-demo only).
        foreign = etl.coverage_validity("COV-FPC", "some-other-tenant")
        self.assertIsNone(foreign.lower)
        self.assertIsNone(foreign.upper)

    # spec: F26.ac11 — loading the SAME canonical workbook for a different tenant slug leaves COV-FPC
    # unbounded end-to-end (no demo window stamped by read_snapshot).
    def test_foreign_tenant_snapshot_leaves_fpc_unbounded(self):
        etl = load_etl()
        other = etl.read_snapshot(DATA, include_pii=False, tenant_slug="some-other-tenant")
        fpc = next(r for r in other.tables["coverage_rules"] if r["rule_id"] == "COV-FPC")
        self.assertIsNone(fpc["validity"].lower)
        self.assertIsNone(fpc["validity"].upper)

    # spec: F26.ac11 — the demo-approved NYC-FPC-COVERAGE verification is NOT imported for a non-demo
    # tenant: the default row is stripped to VERIFY (no verified_on / source_url) while its encoding stays,
    # so a new tenant is never implicitly marked verified by loading the default workbook. maven-demo keeps
    # the approval.
    def test_non_demo_tenant_does_not_inherit_fpc_verification(self):
        etl = load_etl()
        demo = next(r for r in etl.read_snapshot(DATA, include_pii=False, tenant_slug="maven-demo")
                    .tables["labor_rules"] if r["rule_id"] == "NYC-FPC-COVERAGE")
        self.assertEqual(demo["verification_status"], "VERIFIED")
        self.assertIsNotNone(demo["verified_on"])
        other = next(r for r in etl.read_snapshot(DATA, include_pii=False, tenant_slug="acme-coffee")
                     .tables["labor_rules"] if r["rule_id"] == "NYC-FPC-COVERAGE")
        self.assertEqual(other["verification_status"], "VERIFY")
        self.assertIsNone(other["verified_on"])
        self.assertIsNone(other["source_url"])
        # The legal encoding (metric + citation) is retained; only the demo approval is stripped.
        self.assertEqual(other["metric"], "supervising_certified_staff_on_site")
        self.assertIn("§81.15(a)", other["source_citation"])

    # spec: F26.ac11 — stripping is scoped to the EXACT default demo-approved signature: an independently
    # verified customer row (different evidence) loaded for a non-demo tenant is left untouched.
    def test_non_demo_independent_customer_verification_is_preserved(self):
        etl = load_etl()
        base = next(r for r in etl.read_snapshot(DATA, include_pii=False, tenant_slug="acme-coffee")
                    .tables["labor_rules"] if r["rule_id"] == "NYC-FPC-COVERAGE")
        customer = dict(base, verification_status="VERIFIED", verified_on=date(2027, 1, 1),
                        source_url="https://acme.example/own-food-protection-cert")
        etl.neutralize_non_demo_fpc([customer], "acme-coffee")
        self.assertEqual(customer["verification_status"], "VERIFIED")
        self.assertEqual(customer["source_url"], "https://acme.example/own-food-protection-cert")

    # spec: F44.ac2
    # spec: F77.ac6
    @unittest.skipUnless(os.environ.get("DATABASE_URL"), "DATABASE_URL required for PostgreSQL integration")
    def test_second_load_is_an_identical_snapshot(self):
        etl = load_etl()
        dsn = os.environ["DATABASE_URL"]
        first = etl.load_snapshot(dsn, "maven-demo", DATA)
        with psycopg.connect(dsn) as conn:
            certified = conn.execute("""
                SELECT employee_id FROM employees
                WHERE tenant_id = (SELECT id FROM tenants WHERE slug = %s) AND food_protection_cert IS TRUE
                ORDER BY employee_id
            """, ("maven-demo",)).fetchall()
            statement = """
                SELECT employee_id, valid_from, valid_to, id FROM employee_credentials
                WHERE tenant_id = (SELECT id FROM tenants WHERE slug = %s) AND credential_type = 'food_protection'
                ORDER BY employee_id, valid_from
            """
            credentials = conn.execute(statement, ("maven-demo",)).fetchall()
            self.assertTrue(certified)
            self.assertEqual([row[:3] for row in credentials], [
                (employee_id, date.min, None) for (employee_id,) in certified
            ])
            second = etl.load_snapshot(dsn, "maven-demo", DATA)
            self.assertEqual(conn.execute(statement, ("maven-demo",)).fetchall(), credentials)
        self.assertEqual(first.target_counts, second.target_counts)
        self.assertNotIn("employee_credentials", second.source_counts)
        self.assertEqual(second.anomalies, [])

    # spec: F44.ac3
    def test_bulk_tables_use_copy_staging_path(self):
        etl = load_etl()
        self.assertEqual(etl.BULK_TABLES,
                         {"transactions", "weather_hourly", "weather_daily", "rule_eval_log"})

    # spec: F44.ac4
    def test_invalid_store_fails_before_any_database_mutation(self):
        etl = load_etl()
        snapshot = etl.read_snapshot(DATA, include_pii=False)
        invalid = copy.deepcopy(snapshot)
        invalid.tables["transactions"][0]["store_id"] = 999
        with self.assertRaisesRegex(etl.ETLValidationError, "store_id.*999"):
            etl.validate_snapshot(invalid)

    # spec: F44.ac4
    def test_missing_rule_id_fails_closed(self):
        etl = load_etl()
        snapshot = etl.read_snapshot(DATA, include_pii=False)
        invalid = copy.deepcopy(snapshot)
        invalid.tables["labor_rules"][0]["rule_id"] = None
        with self.assertRaisesRegex(etl.ETLValidationError, "rule_id"):
            etl.validate_snapshot(invalid)

    # spec: F44.ac5
    def test_pii_requires_explicit_opt_in(self):
        etl = load_etl()
        public = etl.read_snapshot(DATA, include_pii=False)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = snapshot_data_dir_with_private_pii(Path(tmp), [
                [1001, "001020003", "02134"],
            ])
            private = etl.read_snapshot(data_dir, include_pii=True)
        self.assertNotIn("employee_pii", public.tables)
        self.assertEqual(len(private.tables["employee_pii"]), 1)

    # spec: F44.ac4 — BUG-005: text identifiers retain leading zeros.
    def test_text_like_values_are_not_shape_coerced(self):
        etl = load_etl()
        self.assertEqual(etl.null("02134"), "02134")
        self.assertEqual(etl.null("001-02-0003"), "001-02-0003")

    # spec: F44.ac4 — BUG-005 / D7: read by declared destination type, not value shape.
    def test_snapshot_preserves_textual_pii_identifiers_and_integer_targets(self):
        etl = load_etl()
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = snapshot_data_dir_with_private_pii(Path(tmp), [
                [1001, "001020003", "02134"],
            ])
            snapshot = etl.read_snapshot(data_dir, include_pii=True)

        pii = snapshot.tables["employee_pii"][0]
        self.assertEqual(pii["ssn"], "001020003")
        self.assertIsInstance(pii["ssn"], str)
        self.assertEqual(pii["zipcode"], "02134")
        self.assertIsInstance(pii["zipcode"], str)
        # `skill_level` targets an integer column; numeric whole numbers stay integers.
        self.assertEqual(snapshot.tables["employees"][0]["skill_level"], 1)
        self.assertIsInstance(snapshot.tables["employees"][0]["skill_level"], int)

    # spec: F44.ac3 — BUG-006: all row keys participate in COPY staging.
    def test_columns_are_the_union_of_every_row(self):
        etl = load_etl()
        self.assertEqual(etl.columns([{"a": 1}, {"a": 2, "b": 99}]), ["a", "b"])

    # spec: F44.ac4 — BUG-007: private rows receive the same preflight validation.
    def test_duplicate_private_employee_is_rejected_before_load(self):
        etl = load_etl()
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = snapshot_data_dir_with_private_pii(Path(tmp), [
                [1001, "001020003", "02134"],
            ])
            snapshot = etl.read_snapshot(data_dir, include_pii=True)
        snapshot.tables["employee_pii"].append(dict(snapshot.tables["employee_pii"][0]))
        with self.assertRaisesRegex(etl.ETLValidationError, "employee_pii.*duplicate"):
            etl.validate_snapshot(snapshot)

    # spec: F44.ac2 — BUG-008: multiple evaluations can share a legacy shift.
    def test_legacy_shift_derivation_deduplicates_many_evaluations(self):
        etl = load_etl()
        logs = [{"tenant_id": etl.TENANT, "schedule_id": etl.legacy_uuid("SCH-1"),
                 "shift_id": etl.legacy_uuid("SH-1")},
                {"tenant_id": etl.TENANT, "schedule_id": etl.legacy_uuid("SCH-1"),
                 "shift_id": etl.legacy_uuid("SH-1")}]
        schedules, shifts = etl.derive_legacy_schedule_rows(logs)
        self.assertEqual(len(schedules), 1)
        self.assertEqual(len(shifts), 1)

    # spec: F44.ac2 — BUG-009: tenant loads never prune global references.
    def test_global_weather_codes_are_upsert_only(self):
        etl = load_etl()
        self.assertNotIn("weather_codes", etl.tables_to_prune({"weather_codes": [], "employees": []}))


if __name__ == "__main__":
    unittest.main()
