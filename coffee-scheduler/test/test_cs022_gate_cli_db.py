"""CS-022 end-to-end CLI contract against a disposable migrated PostgreSQL.

`test_cs022_coverage_law_db.py` drives `load_tenant_rules` inside a rolled-back
transaction on a caller-held connection. This module instead exercises the full
`main()` entry point: argument parsing, the `app_ro` REPEATABLE READ session that
`tenant_session` opens for itself, `_load_database` redaction, and the process
exit code. It therefore commits a scoped synthetic tenant and removes it (ON
DELETE CASCADE) in cleanup, and never reads or mutates the canonical maven-demo
seed.
"""
import os
import sys
import unittest
from io import StringIO
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compliance.coverage_law_gate import main

DSN = os.environ.get("DATABASE_URL")


@unittest.skipUnless(DSN, "DATABASE_URL is not set (CS-022 CLI database suite)")
class GateCliDatabaseTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        from data_access.session import open_session_context

        self.open_session_context = open_session_context
        # Owner connection, used only to bootstrap and tear down the tenant root.
        self.admin = psycopg.connect(DSN, connect_timeout=5)
        self.addCleanup(self.admin.close)
        self.tenant = str(uuid4())
        self.slug = f"cs022-cli-{self.tenant}"
        self.addCleanup(self._drop_tenant)
        with self.admin.transaction():
            self.admin.execute(
                "INSERT INTO tenants (id, slug, name, status, jurisdiction) "
                "VALUES (%s, %s, 'CS-022 CLI synthetic tenant', 'active', 'NYC')",
                (self.tenant, self.slug),
            )
        self._seed_valid_food_protection_link()

    def _drop_tenant(self):
        with self.admin.transaction():
            self.admin.execute("DELETE FROM tenants WHERE id = %s", (self.tenant,))

    def _write(self, statements):
        with self.admin.transaction():
            self.open_session_context(self.admin, role="app_rw", tenant_id=self.tenant)
            for sql, params in statements:
                self.admin.execute(sql, params)

    def _seed_valid_food_protection_link(self):
        # A resolved, verified, runtime-enforceable LAW citation: the gate passes.
        self._write([
            ("""INSERT INTO labor_rules
                    (tenant_id, rule_id, jurisdiction, enforcement, metric, operator, value_num, unit,
                     effective_from, source_citation, source_url, verification_status, verified_on)
                VALUES (%s, 'NYC-FPC-COVERAGE', 'NYC', 'HARD', 'supervising_certified_staff_on_site',
                        '>=', 1, 'HEADCOUNT', '2030-01-01', 'Synthetic § 1',
                        'https://example.invalid/rule', 'VERIFIED', '2030-01-01')""", (self.tenant,)),
            ("""INSERT INTO coverage_rules (tenant_id, rule_id, description, value, basis, validity)
                VALUES (%s, 'COV-FPC', 'LAW NYC-FPC-COVERAGE', NULL, 'LAW (reference)',
                        '[2030-01-01,2030-02-01)'::daterange)""", (self.tenant,)),
        ])

    def _run(self, slug=None):
        output = StringIO()
        code = main(["--tenant-id", self.tenant, "--tenant-slug", slug or self.slug], output=output)
        return code, output.getvalue()

    # spec: F26.ac6 — the live CLI loads app_ro RLS-scoped rules and passes a clean reconciliation.
    def test_cli_happy_path_exits_zero(self):
        code, out = self._run()
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)
        self.assertNotIn("FAIL", out)
        self.assertNotIn(DSN, out)

    # spec: F26.ac8 — an injected unverified LAW citation fails the live CLI; restoring VERIFIED passes.
    def test_cli_unverified_citation_exits_one(self):
        self._write([("UPDATE labor_rules SET verification_status='VERIFY' WHERE rule_id='NYC-FPC-COVERAGE'", ())])
        code, out = self._run()
        self.assertEqual(code, 1, out)
        self.assertIn("coverage=COV-FPC labor=NYC-FPC-COVERAGE", out)
        self.assertIn("condition=unverified_rule", out)
        self.assertNotIn(DSN, out)
        self._write([("UPDATE labor_rules SET verification_status='VERIFIED' WHERE rule_id='NYC-FPC-COVERAGE'", ())])
        self.assertEqual(self._run()[0], 0)

    # spec: F26.ac4 — a date gap under the coverage window fails the live CLI with the gap interval.
    def test_cli_date_gap_exits_one(self):
        self._write([("UPDATE labor_rules SET effective_from='2030-01-10' WHERE rule_id='NYC-FPC-COVERAGE'", ())])
        code, out = self._run()
        self.assertEqual(code, 1, out)
        self.assertIn("condition=date_gap", out)
        self.assertIn("interval=[2030-01-01,2030-01-10)", out)

    # spec: F26.ac6 — a mismatched tenant slug is a setup error (exit 2), without leaking the DSN.
    def test_cli_tenant_identity_mismatch_exits_two(self):
        code, out = self._run(slug="cs022-cli-wrong")
        self.assertEqual(code, 2, out)
        self.assertIn("SETUP ERROR", out)
        self.assertNotIn(DSN, out)


if __name__ == "__main__":
    sys.exit(unittest.main())
