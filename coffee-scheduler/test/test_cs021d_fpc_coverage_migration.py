"""CS-021d / CS-022 — disposable-DB tests for the BOUNDED migration-0047 populated upgrade.

Migration 0047 reconciles ONLY the maven-demo canonical rows (labor_rules NYC-FPC-COVERAGE and
coverage_rules COV-FPC), and only while each still carries its full legacy signature. These tests
exercise the migration's own UPDATE statements against the seeded canonical rows inside a rolled-back
transaction and prove: a legacy row is promoted (and its COV-FPC window bounded), the step is
idempotent on an already-upgraded row, a tenant/operator fork is preserved, and downgrade restores
the exact legacy signature.

Gated: runs only with a migrated+seeded DISPOSABLE Postgres (CS061B_DATABASE_INTEGRATION=1 and
DATABASE_URL set). It writes rows but rolls everything back, and never points at production.

Run: CS061B_DATABASE_INTEGRATION=1 DATABASE_URL=postgresql://... \
     python3 -m pytest test/test_cs021d_fpc_coverage_migration.py -q
"""

import importlib.util
import os
import sys
import unittest
from pathlib import Path

import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DSN = os.environ.get("DATABASE_URL")
GATED = os.environ.get("CS061B_DATABASE_INTEGRATION") == "1"
MAVEN = "00000000-0000-0000-0000-000000000001"

_MIGRATION = ROOT / "db" / "migrations" / "versions" / "0047_cs021d_fpc_coverage_reconcile.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("m0047", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(DSN and GATED, "disposable DB not configured (set CS061B_DATABASE_INTEGRATION=1 + DATABASE_URL)")
class FpcCoverageMigrationTests(unittest.TestCase):
    def setUp(self):
        import sqlalchemy as sa

        self.m = _load_migration()
        # Drive the migration's SQLAlchemy text() statements exactly as alembic does (`:param` binds),
        # on an owner/migrator connection (BYPASSRLS), inside a transaction rolled back in cleanup.
        url = DSN if "+psycopg" in DSN else DSN.replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = sa.create_engine(url)
        self.addCleanup(self.engine.dispose)
        self.conn = self.engine.connect()
        self.addCleanup(self.conn.close)
        self.trans = self.conn.begin()
        self.addCleanup(self.trans.rollback)

    def _run(self, sql, params):
        return self.conn.execute(sql, params).rowcount

    def _labor(self):
        row = self.conn.execute(sa.text(
            """SELECT r.metric, r.verification_status, r.verified_on::text, r.source_url, r.source_citation
               FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
               WHERE t.slug='maven-demo' AND r.rule_id='NYC-FPC-COVERAGE'""")).fetchone()
        return dict(zip(("metric", "status", "verified_on", "url", "citation"), row, strict=False))

    def _coverage_lower(self):
        return self.conn.execute(sa.text(
            """SELECT lower(c.validity) FROM coverage_rules c JOIN tenants t ON t.id = c.tenant_id
               WHERE t.slug='maven-demo' AND c.rule_id='COV-FPC'""")).fetchone()[0]

    def _revert_to_legacy(self):
        # The seeded canonical row is already upgraded; drive it back to the legacy signature.
        self._run(self.m._UNBOUND_COVERAGE, self.m._COVERAGE_PARAMS)
        self._run(self.m._REVERT_LABOR, self.m._LABOR_PARAMS)

    # spec: F26.ac11 — a legacy canonical row is promoted to the verified exact-supervision shape and
    # COV-FPC is bounded to the demo window; downgrade restores the exact legacy signature.
    def test_legacy_row_is_promoted_then_reverted(self):
        self._revert_to_legacy()
        legacy = self._labor()
        self.assertEqual(legacy["metric"], "certified_staff_on_site")
        self.assertEqual(legacy["status"], "VERIFY")
        self.assertIsNone(legacy["verified_on"])
        self.assertIsNone(self._coverage_lower())

        self.assertEqual(self._run(self.m._PROMOTE_LABOR, self.m._LABOR_PARAMS), 1)
        self.assertEqual(self._run(self.m._BOUND_COVERAGE, self.m._COVERAGE_PARAMS), 1)
        promoted = self._labor()
        self.assertEqual(promoted["metric"], "supervising_certified_staff_on_site")
        self.assertEqual(promoted["status"], "VERIFIED")
        self.assertEqual(promoted["verified_on"], "2025-12-10")
        self.assertIn("§81.15(a)", promoted["citation"])
        self.assertEqual(str(self._coverage_lower()), "2026-01-01")

        self.assertEqual(self._run(self.m._UNBOUND_COVERAGE, self.m._COVERAGE_PARAMS), 1)
        self.assertEqual(self._run(self.m._REVERT_LABOR, self.m._LABOR_PARAMS), 1)
        self.assertEqual(self._labor()["metric"], "certified_staff_on_site")
        self.assertIsNone(self._coverage_lower())

    # spec: F26.ac11 — idempotent: on the already-upgraded canonical seed, the upgrade touches 0 rows.
    def test_upgrade_is_idempotent_on_upgraded_seed(self):
        self.assertEqual(self._run(self.m._PROMOTE_LABOR, self.m._LABOR_PARAMS), 0)
        self.assertEqual(self._run(self.m._BOUND_COVERAGE, self.m._COVERAGE_PARAMS), 0)

    # spec: F26.ac11 — a fork of the canonical labor row (any guarded field changed) is NOT promoted.
    def test_labor_fork_is_preserved(self):
        self._revert_to_legacy()
        # Simulate an operator fork: a different source_citation on the otherwise-legacy row.
        self.conn.execute(sa.text(
            "UPDATE labor_rules SET source_citation='Operator fork citation' WHERE rule_id='NYC-FPC-COVERAGE'"))
        self.assertEqual(self._run(self.m._PROMOTE_LABOR, self.m._LABOR_PARAMS), 0)
        self.assertEqual(self._labor()["status"], "VERIFY")

    # spec: F26.ac11 — a fork of the COV-FPC window (already bounded differently) is NOT re-bounded.
    def test_coverage_fork_is_preserved(self):
        self.conn.execute(sa.text(
            "UPDATE coverage_rules SET validity='[2025-06-01,)'::daterange WHERE rule_id='COV-FPC'"))
        self.assertEqual(self._run(self.m._BOUND_COVERAGE, self.m._COVERAGE_PARAMS), 0)
        self.assertEqual(str(self._coverage_lower()), "2025-06-01")

    # spec: F26.ac11 — the FULL immutable labor signature is guarded: a fork of the THRESHOLD, the SCOPE
    # (jurisdiction / applicability filters) or the VERSION (effective dates) is NOT promoted or reverted,
    # even though those fields are unchanged by the approval itself.
    def test_labor_meaning_scope_version_forks_are_preserved(self):
        forks = {
            "threshold": "UPDATE labor_rules SET value_num = 2 WHERE rule_id='NYC-FPC-COVERAGE'",
            "scope_jurisdiction": "UPDATE labor_rules SET jurisdiction = 'NY-STATE' WHERE rule_id='NYC-FPC-COVERAGE'",
            "scope_filter": "UPDATE labor_rules SET applies_age_min = 16 WHERE rule_id='NYC-FPC-COVERAGE'",
            "scope_enforcement": "UPDATE labor_rules SET enforcement = 'SOFT_COST' WHERE rule_id='NYC-FPC-COVERAGE'",
            "version_from": "UPDATE labor_rules SET effective_from = '2025-01-01' WHERE rule_id='NYC-FPC-COVERAGE'",
            "version_to": "UPDATE labor_rules SET effective_to = '2027-01-01' WHERE rule_id='NYC-FPC-COVERAGE'",
        }
        for label, mutate in forks.items():
            with self.subTest(fork=label):
                sp = self.conn.begin_nested()
                self._revert_to_legacy()           # otherwise-legacy row ...
                self.conn.execute(sa.text(mutate))  # ... with one meaning/scope/version field forked.
                self.assertEqual(self._run(self.m._PROMOTE_LABOR, self.m._LABOR_PARAMS), 0)
                self.assertEqual(self._labor()["status"], "VERIFY")
                sp.rollback()

    # spec: F26.ac11 — the UPGRADED (approved) signature is likewise guarded on downgrade: a fork of a
    # meaning/scope/version field on the approved row is NOT reverted.
    def test_approved_signature_fork_is_not_reverted(self):
        self.conn.execute(sa.text("UPDATE labor_rules SET jurisdiction = 'NY-STATE' WHERE rule_id='NYC-FPC-COVERAGE'"))
        self.assertEqual(self._run(self.m._REVERT_LABOR, self.m._LABOR_PARAMS), 0)
        self.assertEqual(self._labor()["status"], "VERIFIED")

    # spec: F26.ac11 — the COV-FPC meaning fields are guarded: a fork of the description or basis (the LAW
    # marker/link) keeps its own window and is NOT re-bounded, even when still unbounded.
    def test_coverage_description_and_basis_forks_are_preserved(self):
        for label, mutate in {
            "description": "UPDATE coverage_rules SET description = 'Operator-reworded coverage' WHERE rule_id='COV-FPC'",
            "basis": "UPDATE coverage_rules SET basis = 'POLICY' WHERE rule_id='COV-FPC'",
            "value": "UPDATE coverage_rules SET value = '2' WHERE rule_id='COV-FPC'",
        }.items():
            with self.subTest(fork=label):
                sp = self.conn.begin_nested()
                self.conn.execute(sa.text("UPDATE coverage_rules SET validity = daterange(NULL, NULL, '[)') WHERE rule_id='COV-FPC'"))
                self.conn.execute(sa.text(mutate))
                self.assertEqual(self._run(self.m._BOUND_COVERAGE, self.m._COVERAGE_PARAMS), 0)
                self.assertIsNone(self._coverage_lower())
                sp.rollback()


if __name__ == "__main__":
    unittest.main()
