"""CS-021 / F19 — disposable-DB tests for the BOUNDED labor_rule_templates upgrade.

CS-021 promotes exactly one template version (NY-MEAL-EVENING, 2026-01-01: VERIFY -> VERIFIED). The
broad "refresh all canonical metadata" option was removed as unsafe; `upgrade_cs021_templates`
promotes only that one row, and only when the template row is still the exact pre-CS-021 canonical
row (full structural/scope/effective match against maven-demo + known prior metadata). These tests
prove an unrelated rule, a waiver/scope/effective-date fork, and a metadata-only override are all
preserved, the clean row is promoted, and the step is idempotent.

Gated: runs only with a DISPOSABLE Postgres (CS061B_DATABASE_INTEGRATION=1 and DATABASE_URL set).
Never point this at a shared or production database — it writes rows, though it rolls everything back.
The connection role must write labor_rules under FORCE RLS (the owner/migrator role the seed script
uses). All fixtures use synthetic slugs/jurisdictions and the transaction is rolled back.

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

from seed_rule_templates import upgrade_cs021_clopen_waiver, upgrade_cs021_templates  # noqa: E402

DSN = os.environ.get("DATABASE_URL")
GATED = os.environ.get("CS061B_DATABASE_INTEGRATION") == "1"

RULE_ID = "NY-MEAL-EVENING"
EFFECTIVE = "2026-01-01"
SRC_JUR = "NY-STATE"
TARGET_JUR = "CS021-TEST-JUR"  # synthetic template jurisdiction, never the real NY-STATE+NYC

# Structural / eligibility / scope / effective columns — identical on source and a clean template.
STRUCT = dict(
    rule_category="MEAL", rule_jurisdiction=SRC_JUR, wage_order="ALL", enforcement="HARD",
    applies_age_min=None, applies_age_max=None, applies_school_status=None, applies_day_type=None,
    applies_season=None, requires_employer_flag=None, metric="break_minutes", operator=">=",
    value_num=20, value_time=None, value_text="17:00-19:00", unit="MINUTES",
    consequence="Workday from before 11:00 to after 19:00 needs extra 20-min evening meal",
    waivable_by_consent=False, waiver_doc_required=False, priority=42, effective_to=None,
)
# Exact pre-CS-021 template metadata (the promotion guard) and the post-CS-021 canonical metadata.
PRIOR = dict(verification_status="VERIFY", verified_on=None, source_url="https://dol.ny.gov/",
             source_citation="NY Labor Law §162", notes="Confirm window")
CANON = dict(verification_status="VERIFIED", verified_on="2026-11-28",
             source_url="https://www.nysenate.gov/legislation/laws/LAB/162",
             source_citation="NY Labor Law §162", notes="Confirm window")


@unittest.skipUnless(DSN and GATED, "disposable DB not configured (set CS061B_DATABASE_INTEGRATION=1 + DATABASE_URL)")
class Cs021TemplateUpgradeTests(unittest.TestCase):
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
        # The post-CS-021 canonical source row (what the ETL would have upserted into maven-demo).
        src = dict(STRUCT, **CANON)
        src["jurisdiction"] = src.pop("rule_jurisdiction")  # labor_rules column name
        cols = ["tenant_id", "rule_id", "effective_from", *src]
        self.conn.execute(
            f"INSERT INTO labor_rules ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (self.tenant, RULE_ID, EFFECTIVE, *src.values()),
        )

    def _insert_template(self, *, rule_id=RULE_ID, struct=STRUCT, metadata=PRIOR):
        cols = dict(jurisdiction=TARGET_JUR, rule_id=rule_id, effective_from=EFFECTIVE, **struct, **metadata)
        keys = list(cols)
        self.conn.execute(
            f"INSERT INTO labor_rule_templates ({', '.join(keys)}) VALUES ({', '.join(['%s'] * len(keys))})",
            tuple(cols[k] for k in keys),
        )

    def _upgrade(self):
        with self.conn.cursor() as cur:
            return upgrade_cs021_templates(cur, source_slug=self.slug, target_jurisdiction=TARGET_JUR)

    def _template(self, rule_id=RULE_ID):
        row = self.conn.execute(
            """SELECT verification_status, verified_on::text, source_url, notes
               FROM labor_rule_templates WHERE jurisdiction=%s AND rule_id=%s AND effective_from=%s""",
            (TARGET_JUR, rule_id, EFFECTIVE),
        ).fetchone()
        return dict(zip(("verification_status", "verified_on", "source_url", "notes"), row, strict=False))

    # spec: F19.ac4 — the clean pre-CS-021 NY-MEAL-EVENING template row is promoted to VERIFIED.
    def test_clean_row_is_promoted(self):
        self._insert_template()
        self.assertEqual(self._upgrade(), 1)
        after = self._template()
        self.assertEqual(after["verification_status"], "VERIFIED")
        self.assertEqual(after["verified_on"], "2026-11-28")
        self.assertEqual(after["source_url"], CANON["source_url"])

    # spec: F19.ac4 — idempotent: a second run promotes zero rows.
    def test_upgrade_is_idempotent(self):
        self._insert_template()
        self.assertEqual(self._upgrade(), 1)
        self.assertEqual(self._upgrade(), 0)

    # spec: F19.ac4 — an unrelated rule's template is never touched.
    def test_unrelated_rule_is_untouched(self):
        self._insert_template(rule_id="NY-SPREAD-10H")
        self.assertEqual(self._upgrade(), 0)
        self.assertEqual(self._template("NY-SPREAD-10H")["verification_status"], "VERIFY")

    # spec: F19.ac4 — a waiver-flag fork is preserved (structural mismatch).
    def test_waiver_fork_is_preserved(self):
        self._insert_template(struct=dict(STRUCT, waivable_by_consent=True))
        self.assertEqual(self._upgrade(), 0)
        self.assertEqual(self._template()["verification_status"], "VERIFY")

    # spec: F19.ac4 — an effective-date (effective_to) fork is preserved.
    def test_effective_date_fork_is_preserved(self):
        self._insert_template(struct=dict(STRUCT, effective_to="2027-01-01"))
        self.assertEqual(self._upgrade(), 0)
        self.assertEqual(self._template()["verification_status"], "VERIFY")

    # spec: F19.ac4 — a scope fork (requires_employer_flag) is preserved.
    def test_scope_fork_is_preserved(self):
        self._insert_template(struct=dict(STRUCT, requires_employer_flag="fww_covered=TRUE"))
        self.assertEqual(self._upgrade(), 0)
        self.assertEqual(self._template()["verification_status"], "VERIFY")

    # spec: F19.ac4 — a metadata-only override (changed notes) is preserved, not promoted.
    def test_metadata_override_is_preserved(self):
        self._insert_template(metadata=dict(PRIOR, notes="operator override note"))
        self.assertEqual(self._upgrade(), 0)
        after = self._template()
        self.assertEqual(after["verification_status"], "VERIFY")
        self.assertEqual(after["notes"], "operator override note")


# --- CS-021 round 3: NYC-FWW-CLOPEN waiver-guard template transition ---------------------------------
CLOPEN_RULE = "NYC-FWW-CLOPEN"
# Structural identity shared by the canonical source (waivable False) and a clean stale template (True).
CLOPEN_STRUCT = dict(
    rule_category="FAIR_WORKWEEK", rule_jurisdiction="NYC", wage_order="ALL", enforcement="SOFT_COST",
    applies_age_min=None, applies_age_max=None, applies_school_status=None, applies_day_type=None,
    applies_season=None, requires_employer_flag="fww_covered=TRUE", metric="rest_hours_between_shifts",
    operator=">=", value_num=11, value_time=None, value_text="Close-then-open needs consent + premium",
    unit="HOURS", consequence="Premium per clopening if consented", waiver_doc_required=False,
    priority=72, effective_to=None,
)
CLOPEN_META = dict(verification_status="VERIFY", verified_on=None,
                   source_url="https://nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf",
                   source_citation="NYC Admin Code §20-1231", notes="clopening note")


@unittest.skipUnless(DSN and GATED, "disposable DB not configured (set CS061B_DATABASE_INTEGRATION=1 + DATABASE_URL)")
class Cs021ClopenWaiverUpgradeTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(DSN, connect_timeout=5)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.conn.execute("BEGIN")
        self.slug = f"cs021-clopen-{uuid4()}"
        self.tenant = str(uuid4())
        self.conn.execute(
            "INSERT INTO tenants (id, slug, name, status) VALUES (%s, %s, 'CS-021 clopen source', 'active')",
            (self.tenant, self.slug),
        )
        # Canonical source: protected (waivable_by_consent FALSE).
        src = dict(CLOPEN_STRUCT, waivable_by_consent=False, **CLOPEN_META)
        src["jurisdiction"] = src.pop("rule_jurisdiction")
        cols = ["tenant_id", "rule_id", "effective_from", *src]
        self.conn.execute(
            f"INSERT INTO labor_rules ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
            (self.tenant, CLOPEN_RULE, EFFECTIVE, *src.values()),
        )

    def _insert_template(self, *, rule_id=CLOPEN_RULE, waivable=True, struct=None, metadata=CLOPEN_META):
        struct = struct or CLOPEN_STRUCT
        cols = dict(jurisdiction=TARGET_JUR, rule_id=rule_id, effective_from=EFFECTIVE,
                    **struct, waivable_by_consent=waivable, **metadata)
        keys = list(cols)
        self.conn.execute(
            f"INSERT INTO labor_rule_templates ({', '.join(keys)}) VALUES ({', '.join(['%s'] * len(keys))})",
            tuple(cols[k] for k in keys),
        )

    def _upgrade(self):
        with self.conn.cursor() as cur:
            return upgrade_cs021_clopen_waiver(cur, source_slug=self.slug, target_jurisdiction=TARGET_JUR)

    def _template_row(self, rule_id=CLOPEN_RULE):
        return self.conn.execute(
            """SELECT waivable_by_consent, notes FROM labor_rule_templates
               WHERE jurisdiction=%s AND rule_id=%s AND effective_from=%s""",
            (TARGET_JUR, rule_id, EFFECTIVE),
        ).fetchone()

    # spec: F19.ac8 — a stale waivable=TRUE clopening template is flipped to FALSE.
    def test_stale_waivable_row_is_flipped(self):
        self._insert_template(waivable=True)
        self.assertEqual(self._upgrade(), 1)
        self.assertFalse(self._template_row()[0])

    # spec: F19.ac8 — idempotent: an already-FALSE row is left alone.
    def test_already_false_row_is_noop(self):
        self._insert_template(waivable=False)
        self.assertEqual(self._upgrade(), 0)

    # spec: F19.ac8 — a structural fork (different value_num) is preserved.
    def test_structural_fork_is_preserved(self):
        self._insert_template(waivable=True, struct=dict(CLOPEN_STRUCT, value_num=10))
        self.assertEqual(self._upgrade(), 0)
        self.assertTrue(self._template_row()[0])

    # spec: F19.ac8 — metadata is NOT touched (notes/override and history preserved).
    def test_metadata_is_not_touched(self):
        self._insert_template(waivable=True, metadata=dict(CLOPEN_META, notes="operator note"))
        self.assertEqual(self._upgrade(), 1)
        waivable, notes = self._template_row()
        self.assertFalse(waivable)
        self.assertEqual(notes, "operator note")

    # spec: F19.ac8 — an unrelated rule's template is never touched.
    def test_unrelated_rule_is_untouched(self):
        self._insert_template(rule_id="NY-MEAL-EVENING", waivable=True)
        self.assertEqual(self._upgrade(), 0)
        self.assertTrue(self._template_row("NY-MEAL-EVENING")[0])


if __name__ == "__main__":
    unittest.main()
