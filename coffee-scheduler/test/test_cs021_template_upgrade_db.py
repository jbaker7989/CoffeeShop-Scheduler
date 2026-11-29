"""CS-021 / F19 — disposable-DB tests for the guarded labor_rule_templates refresh.

These cover the audit gap: seed_rule_templates seeds with ON CONFLICT DO NOTHING, so an existing
install's template metadata is never refreshed. `refresh_canonical_templates` (exposed for tests as
`refresh_templates_sql`) is a bounded, rerunnable, guarded UPDATE.

Gated: runs only with a DISPOSABLE Postgres (CS061B_DATABASE_INTEGRATION=1 and DATABASE_URL set).
Never point this at a shared or production database — it writes rows, though it rolls everything back.
The connection role must be able to write labor_rules under FORCE RLS (the owner/migrator role the
seed script itself uses). All fixtures use synthetic slugs/jurisdictions/rule_ids so they cannot
collide with maven-demo or the NY-STATE+NYC canonical template, and the transaction is rolled back.

Run: CS061B_DATABASE_INTEGRATION=1 DATABASE_URL=postgresql://... \
     python3 -m pytest test/test_cs021_template_upgrade_db.py -q
"""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT / "scripts")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from seed_rule_templates import refresh_templates_sql  # noqa: E402

DSN = os.environ.get("DATABASE_URL")
GATED = os.environ.get("CS061B_DATABASE_INTEGRATION") == "1"

RULE_ID = "CS021-TEST-RULE"
EFFECTIVE = "2026-01-01"
SOURCE_JURISDICTION = "NY-STATE"          # must be in the refresh's source_jurisdictions
TARGET_JURISDICTION = "CS021-TEST-JUR"    # synthetic template jurisdiction, never the real one

# Canonical (post-CS-021) metadata the source labor_rule carries.
CANON = dict(
    verification_status="VERIFIED", verified_on="2026-11-28",
    source_citation="NY Labor Law 162(3)", source_url="https://example.test/162",
    notes="canonical CS-021 note",
)
# Structural columns (the guard compares these); a template that differs here is an override.
STRUCT = dict(metric="break_minutes", operator=">=", value_num=20, value_time=None,
              value_text="17:00-19:00", unit="MINUTES", enforcement="HARD", priority=42)


@unittest.skipUnless(DSN and GATED, "disposable DB not configured (set CS061B_DATABASE_INTEGRATION=1 + DATABASE_URL)")
class TemplateRefreshTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(DSN, connect_timeout=5)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.conn.execute("BEGIN")
        self.slug = f"cs021-src-{uuid4()}"
        self.tenant = str(uuid4())
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'CS-021 synthetic source', 'active')",
            (self.tenant, self.slug),
        )
        # The canonical source rule (maven-demo stand-in).
        self.conn.execute(
            """INSERT INTO labor_rules
                   (tenant_id, rule_id, effective_from, jurisdiction, metric, operator, value_num,
                    value_time, value_text, unit, enforcement, priority, verification_status,
                    verified_on, source_citation, source_url, notes)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (self.tenant, RULE_ID, EFFECTIVE, SOURCE_JURISDICTION, STRUCT["metric"], STRUCT["operator"],
             STRUCT["value_num"], STRUCT["value_time"], STRUCT["value_text"], STRUCT["unit"],
             STRUCT["enforcement"], STRUCT["priority"], CANON["verification_status"], CANON["verified_on"],
             CANON["source_citation"], CANON["source_url"], CANON["notes"]),
        )

    def _insert_template(self, *, struct=STRUCT, metadata):
        cols = dict(jurisdiction=TARGET_JURISDICTION, rule_id=RULE_ID, effective_from=EFFECTIVE, **struct, **metadata)
        keys = list(cols)
        self.conn.execute(
            f"INSERT INTO labor_rule_templates ({', '.join(keys)}) VALUES ({', '.join(['%s'] * len(keys))})",
            tuple(cols[k] for k in keys),
        )

    def _refresh(self):
        with self.conn.cursor() as cur:
            return refresh_templates_sql(
                cur, source_slug=self.slug, target_jurisdiction=TARGET_JURISDICTION,
                source_jurisdictions=(SOURCE_JURISDICTION,),
            )

    def _template_metadata(self):
        row = self.conn.execute(
            """SELECT verification_status, verified_on::text, source_citation, source_url, notes
               FROM labor_rule_templates WHERE jurisdiction=%s AND rule_id=%s AND effective_from=%s""",
            (TARGET_JURISDICTION, RULE_ID, EFFECTIVE),
        ).fetchone()
        return dict(zip(("verification_status", "verified_on", "source_citation", "source_url", "notes"), row, strict=False))

    # spec: F19.ac4 — a structurally-identical stale template row is upgraded to canonical metadata.
    def test_stale_identical_row_is_upgraded(self):
        self._insert_template(metadata=dict(
            verification_status="VERIFY", verified_on=None,
            source_citation="old citation", source_url="https://dol.ny.gov/", notes="stale note",
        ))
        self.assertEqual(self._refresh(), 1)
        after = self._template_metadata()
        self.assertEqual(after["verification_status"], "VERIFIED")
        self.assertEqual(after["verified_on"], "2026-11-28")
        self.assertEqual(after["source_url"], CANON["source_url"])
        self.assertEqual(after["notes"], CANON["notes"])

    # spec: F19.ac4 — a structurally-FORKED template (different value_num) is preserved, not clobbered.
    def test_structural_override_is_preserved(self):
        forked = dict(STRUCT, value_num=30)  # an operator override of the threshold
        self._insert_template(struct=forked, metadata=dict(
            verification_status="VERIFY", verified_on=None,
            source_citation="override citation", source_url="https://override.test/", notes="override note",
        ))
        self.assertEqual(self._refresh(), 0)
        after = self._template_metadata()
        self.assertEqual(after["verification_status"], "VERIFY")
        self.assertIsNone(after["verified_on"])
        self.assertEqual(after["notes"], "override note")

    # spec: F19.ac4 — refresh is idempotent: a second run updates zero rows.
    def test_refresh_is_idempotent(self):
        self._insert_template(metadata=dict(
            verification_status="VERIFY", verified_on=None,
            source_citation="old", source_url="https://dol.ny.gov/", notes="stale",
        ))
        self.assertEqual(self._refresh(), 1)
        self.assertEqual(self._refresh(), 0)

    # spec: F19.ac4 — a template already equal to canonical is left untouched.
    def test_already_canonical_row_is_no_op(self):
        self._insert_template(metadata=dict(CANON))
        self.assertEqual(self._refresh(), 0)


if __name__ == "__main__":
    unittest.main()
