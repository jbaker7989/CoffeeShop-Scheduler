"""CS-022 PostgreSQL contract tests. Set DATABASE_URL for a migrated, seeded demo DB."""
import os
import sys
import unittest
from datetime import date
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compliance.coverage_law import DateRange, reconcile
from compliance.coverage_law_gate import GateSetupError, load_tenant_rules

DSN = os.environ.get("DATABASE_URL")
MAVEN = "00000000-0000-0000-0000-000000000001"


@unittest.skipUnless(DSN, "DATABASE_URL is not set (CS-022 database suite)")
class CoverageLawDatabaseTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        from data_access.session import open_session_context

        self.scope = open_session_context
        self.conn = psycopg.connect(DSN, connect_timeout=5)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.conn.execute("BEGIN")

    def create_tenant(self):
        # Bootstrap only the tenant root. All fixture rule writes and reads use app roles.
        tenant = str(uuid4())
        slug = f"cs022-{tenant}"
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'CS-022 synthetic tenant', 'active')",
            (tenant, slug),
        )
        return tenant, slug

    def add_labor_rule(self, tenant, rule_id, *, deleted=False):
        self.conn.execute(
            """INSERT INTO labor_rules
                   (tenant_id, rule_id, effective_from, enforcement, verification_status,
                    verified_on, source_citation, source_url, deleted_at)
               VALUES (%s, %s, '2030-01-01', 'HARD', 'VERIFIED', '2030-01-01',
                       'Synthetic citation', 'https://example.invalid/cs022',
                       CASE WHEN %s THEN now() END)""",
            (tenant, rule_id, deleted),
        )

    def add_coverage_rule(self, tenant, rule_id, description, validity="[2030-01-01,2030-02-01)", *, deleted=False):
        self.conn.execute(
            """INSERT INTO coverage_rules (tenant_id, rule_id, description, validity, deleted_at)
               VALUES (%s, %s, %s, %s::daterange, CASE WHEN %s THEN now() END)""",
            (tenant, rule_id, description, validity, deleted),
        )

    # spec: F26.ac6 — canonical fixture identity, row counts, and range decoding are verified under app-role RLS.
    def test_canonical_seed_identity_and_counts(self):
        self.scope(self.conn, role="app_ro", tenant_id=MAVEN)
        coverage, labor = load_tenant_rules(self.conn, MAVEN, "maven-demo")
        self.assertGreaterEqual(len(coverage), 8)
        self.assertGreaterEqual(len(labor), 31)
        self.assertEqual({row.tenant_id for row in (*coverage, *labor)}, {MAVEN})
        self.assertTrue(any(row.rule_id == "COV-FPC" for row in coverage))
        self.assertTrue(any(row.rule_id == "NYC-FPC-COVERAGE" for row in labor))
        with self.assertRaisesRegex(GateSetupError, "tenant identity"):
            load_tenant_rules(self.conn, MAVEN, "wrong-slug")

    # spec: F26.ac11 — the canonical maven-demo seed reconciles CLEAN: COV-FPC carries the dated demo
    # window [2026-01-01,) and NYC-FPC-COVERAGE is the verified exact-supervision rule (§81.15(a)).
    def test_canonical_demo_window_reconciles_clean(self):
        self.scope(self.conn, role="app_ro", tenant_id=MAVEN)
        coverage, labor = load_tenant_rules(self.conn, MAVEN, "maven-demo")
        cov = next(row for row in coverage if row.rule_id == "COV-FPC")
        self.assertEqual(cov.validity, DateRange(date(2026, 1, 1), None))
        rule = next(row for row in labor if row.rule_id == "NYC-FPC-COVERAGE")
        self.assertEqual(rule.verification_status, "VERIFIED")
        self.assertEqual(rule.metric, "supervising_certified_staff_on_site")
        self.assertEqual((rule.operator, rule.unit, rule.enforcement), (">=", "HEADCOUNT", "HARD"))
        self.assertEqual(rule.verified_on, date(2025, 12, 10))
        self.assertIn("§81.15(a)", rule.source_citation or "")
        # The whole canonical inventory reconciles with no findings (the live gate passes exit 0).
        self.assertEqual(reconcile(coverage, labor), [])

    # spec: F26.ac11 — the demo approval is scoped to the maven-demo seed and is NOT propagated to the
    # global NY-STATE+NYC onboarding template, so a new tenant is not implicitly marked verified.
    def test_demo_approval_not_propagated_to_global_template(self):
        row = self.conn.execute(
            """SELECT verification_status, verified_on, source_url FROM labor_rule_templates
               WHERE jurisdiction='NY-STATE+NYC' AND rule_id='NYC-FPC-COVERAGE'""").fetchone()
        self.assertIsNotNone(row, "NY-STATE+NYC template is missing its NYC-FPC-COVERAGE row")
        self.assertEqual(row[0], "VERIFY")
        self.assertIsNone(row[1], "template must not inherit the demo verified_on")
        self.assertIsNone(row[2], "template must not inherit the demo source_url")

    # spec: F26.ac9 — the canonical rollout cannot pass by dropping its food-protection link.
    def test_canonical_inventory_requires_the_food_protection_link(self):
        self.scope(self.conn, role="app_rw", tenant_id=MAVEN)
        updated = self.conn.execute("""
            UPDATE coverage_rules SET basis='POLICY', description='ordinary coverage', value='1'
            WHERE rule_id='COV-FPC'
        """)
        self.assertEqual(updated.rowcount, 1)
        self.scope(self.conn, role="app_ro", tenant_id=MAVEN)
        with self.assertRaisesRegex(GateSetupError, "canonical coverage inventory"):
            load_tenant_rules(self.conn, MAVEN, "maven-demo")

    # spec: F26.ac9 — live scoped rule rows carry precisely the evidence checked by the pure gate.
    def test_live_verified_legacy_and_exact_supervision_rows(self):
        tenant, slug = self.create_tenant()
        self.conn.execute("UPDATE tenants SET jurisdiction='NYC' WHERE id=%s", (tenant,))
        self.scope(self.conn, role="app_rw", tenant_id=tenant)
        self.add_labor_rule(tenant, "NYC-FPC-COVERAGE")
        self.add_coverage_rule(tenant, "COV-FPC", "LAW NYC-FPC-COVERAGE")
        self.conn.execute("""
            UPDATE labor_rules SET metric='certified_staff_on_site', operator='>=', unit='HEADCOUNT',
                value_num=1, jurisdiction='NYC'
        """)
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        self.assertEqual([f.condition for f in reconcile(*load_tenant_rules(self.conn, tenant, slug))],
                         ["supervision_rule_incompatible"])
        self.scope(self.conn, role="app_rw", tenant_id=tenant)
        self.conn.execute("UPDATE labor_rules SET metric='supervising_certified_staff_on_site', jurisdiction='NY-STATE'")
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        self.assertEqual([f.condition for f in reconcile(*load_tenant_rules(self.conn, tenant, slug))],
                         ["supervision_rule_incompatible"])
        self.scope(self.conn, role="app_rw", tenant_id=tenant)
        self.conn.execute("UPDATE labor_rules SET jurisdiction='NYC'")
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        self.assertEqual(reconcile(*load_tenant_rules(self.conn, tenant, slug)), [])

    # spec: F26.ac2 — foreign and deleted exact IDs cannot resolve a citation.
    # spec: F26.ac6 — tenant and soft-delete scoping applies to both tables, even with visible decoys.
    def test_scoped_live_rows(self):
        tenant, slug = self.create_tenant()
        other, other_slug = self.create_tenant()
        self.scope(self.conn, role="app_rw", tenant_id=other)
        self.add_labor_rule(other, "TEST-FOREIGN")
        self.add_coverage_rule(other, "COV-FOREIGN", "LAW TEST-FOREIGN")
        self.scope(self.conn, role="app_ro", tenant_id=other)
        foreign_coverage, foreign_labor = load_tenant_rules(self.conn, other, other_slug)
        self.assertEqual(reconcile(foreign_coverage, foreign_labor), [])

        self.scope(self.conn, role="app_rw", tenant_id=tenant)
        self.add_labor_rule(tenant, "TEST-FOREIGN-EXT")
        self.add_labor_rule(tenant, "TEST-DELETED", deleted=True)
        self.add_coverage_rule(tenant, "COV-LIVE", "LAW TEST-FOREIGN TEST-DELETED", "(2030-01-01,2030-02-01]")
        self.add_coverage_rule(tenant, "COV-DELETED", "LAW TEST-MISSING", deleted=True)
        self.add_coverage_rule(tenant, "COV-NULL", "LAW TEST-FOREIGN-EXT", None)
        self.add_coverage_rule(tenant, "COV-EMPTY", "LAW TEST-FOREIGN-EXT", "empty")
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        # Exercise the RLS policies independently of the loader's explicit WHERE clauses.
        for query, ids in (
            ("SELECT rule_id FROM coverage_rules", {"COV-LIVE", "COV-NULL", "COV-EMPTY"}),
            ("SELECT rule_id FROM labor_rules", {"TEST-FOREIGN-EXT"}),
        ):
            self.assertEqual({row[0] for row in self.conn.execute(query)}, ids)
        coverage, labor = load_tenant_rules(self.conn, tenant, slug)
        self.assertEqual({row.rule_id: row.validity for row in coverage}, {
            "COV-LIVE": DateRange(date(2030, 1, 2), date(2030, 2, 2)),
            "COV-NULL": None,
            "COV-EMPTY": DateRange(empty=True),
        })
        self.assertEqual([row.rule_id for row in labor], ["TEST-FOREIGN-EXT"])
        self.assertEqual(
            [(f.coverage_rule_id, f.labor_rule_id, f.condition) for f in reconcile(coverage, labor)],
            [("COV-EMPTY", None, "invalid_coverage_validity"), ("COV-LIVE", "TEST-DELETED", "missing_rule"),
             ("COV-LIVE", "TEST-FOREIGN", "missing_rule"), ("COV-NULL", None, "invalid_coverage_validity")],
        )

    # spec: F26.ac6 — missing or incorrectly scoped seed rows cannot pass the database gate.
    def test_missing_seed_fails_closed(self):
        tenant, slug = self.create_tenant()
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        with self.assertRaisesRegex(GateSetupError, "coverage=0 labor=0"):
            load_tenant_rules(self.conn, tenant, slug)
        with self.assertRaisesRegex(GateSetupError, "tenant context"):
            load_tenant_rules(self.conn, MAVEN, "maven-demo")
        self.scope(self.conn, role="app_rw", tenant_id=tenant)
        self.add_coverage_rule(tenant, "COV-CREW", "Business assumption", None)
        self.scope(self.conn, role="app_ro", tenant_id=tenant)
        with self.assertRaisesRegex(GateSetupError, "coverage=1 labor=0"):
            load_tenant_rules(self.conn, tenant, slug)


if __name__ == "__main__":
    unittest.main()
