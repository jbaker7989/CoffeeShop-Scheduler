"""Populate labor_rule_templates from the verified maven-demo NY rule set (BUG-058).

Migration 0016 snapshots the template at migration time, but on a clean bootstrap
``alembic upgrade head`` runs BEFORE the ETL loads maven-demo's labor_rules, so the
migration-time snapshot is empty and onboarding provisioning has no verified rule set.
This idempotent step runs AFTER the ETL (the documented bootstrap order:
migrate -> ETL -> seed_rule_templates) and backfills the template; ``ON CONFLICT DO
NOTHING`` makes re-runs a no-op. Connect as the owner/migrator role (BYPASSRLS) to read
the FORCE-RLS labor_rules.

Run: python3 scripts/seed_rule_templates.py --database-url "$DATABASE_URL"
"""
from __future__ import annotations

import argparse
import sys

import psycopg

_SOURCE_JURISDICTIONS = ("US-FED", "NY-STATE", "NYC")
_TARGET_JURISDICTION = "NY-STATE+NYC"

_SEED_SQL = """
INSERT INTO labor_rule_templates (
 jurisdiction, rule_id, rule_category, rule_jurisdiction, wage_order, enforcement,
 applies_age_min, applies_age_max, applies_school_status, applies_day_type,
 applies_season, requires_employer_flag, metric, operator, value_num, value_time,
 value_text, unit, consequence, waivable_by_consent, waiver_doc_required, priority,
 effective_from, effective_to, source_citation, source_url, verification_status,
 verified_on, notes
)
SELECT %s, r.rule_id, r.rule_category, r.jurisdiction, r.wage_order, r.enforcement,
 r.applies_age_min, r.applies_age_max, r.applies_school_status, r.applies_day_type,
 r.applies_season, r.requires_employer_flag, r.metric, r.operator, r.value_num,
 r.value_time, r.value_text, r.unit, r.consequence, r.waivable_by_consent,
 r.waiver_doc_required, r.priority, r.effective_from, r.effective_to, r.source_citation,
 r.source_url, r.verification_status, r.verified_on, r.notes
FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
WHERE t.slug = 'maven-demo' AND r.jurisdiction = ANY(%s) AND r.deleted_at IS NULL
ON CONFLICT (jurisdiction, rule_id, effective_from) DO NOTHING
"""

# CS-021: `_SEED_SQL` only INSERTs (DO NOTHING), so on an EXISTING install the template rows keep
# their pre-CS-021 metadata even after the ETL refreshes maven-demo's labor_rules — new-tenant
# onboarding (migration 0016 provisioning) would then hand out stale verification_status/verified_on/
# source_url/notes. This bounded, rerunnable UPDATE refreshes the canonical template metadata from the
# current maven-demo labor_rules. It is GUARDED: it only touches template rows whose *structural*
# columns still match canonical, so a tenant-local fork or a deliberate policy override of a template
# row is preserved, not clobbered. It only rewrites rows whose metadata actually changed (idempotent:
# a second run updates zero rows). Structure and keys are never rewritten — only the metadata columns.
_REFRESH_SQL = """
UPDATE labor_rule_templates t
SET verification_status = r.verification_status,
    verified_on        = r.verified_on,
    source_citation    = r.source_citation,
    source_url         = r.source_url,
    notes              = r.notes
FROM labor_rules r JOIN tenants ten ON ten.id = r.tenant_id
WHERE ten.slug = %s AND r.jurisdiction = ANY(%s) AND r.deleted_at IS NULL
  AND t.jurisdiction = %s
  AND t.rule_id = r.rule_id
  AND t.effective_from = r.effective_from
  -- Guard: refresh only rows still structurally identical to canonical (preserve forks/overrides).
  AND t.metric       IS NOT DISTINCT FROM r.metric
  AND t.operator     IS NOT DISTINCT FROM r.operator
  AND t.value_num    IS NOT DISTINCT FROM r.value_num
  AND t.value_time   IS NOT DISTINCT FROM r.value_time
  AND t.value_text   IS NOT DISTINCT FROM r.value_text
  AND t.unit         IS NOT DISTINCT FROM r.unit
  AND t.enforcement  IS NOT DISTINCT FROM r.enforcement
  AND t.priority     IS NOT DISTINCT FROM r.priority
  -- Only rewrite rows whose metadata actually changed (rerunnable no-op once converged).
  AND (t.verification_status, t.verified_on, t.source_citation, t.source_url, COALESCE(t.notes, ''))
      IS DISTINCT FROM
      (r.verification_status, r.verified_on, r.source_citation, r.source_url, COALESCE(r.notes, ''))
"""


def seed(database_url: str) -> int:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(_SEED_SQL, (_TARGET_JURISDICTION, list(_SOURCE_JURISDICTIONS)))
            inserted = cur.rowcount
            total = cur.execute(
                "SELECT count(*) FROM labor_rule_templates WHERE jurisdiction = %s",
                (_TARGET_JURISDICTION,),
            ).fetchone()[0]
        conn.commit()
    print(f"seed_rule_templates: inserted {inserted}, {_TARGET_JURISDICTION} template now has {total} rules")
    return total


def refresh_templates_sql(cur, *, source_slug: str = "maven-demo",
                          target_jurisdiction: str = _TARGET_JURISDICTION,
                          source_jurisdictions=_SOURCE_JURISDICTIONS) -> int:
    """Run the guarded refresh on an open cursor; return rows updated. Used by the CLI and tests."""
    cur.execute(_REFRESH_SQL, (source_slug, list(source_jurisdictions), target_jurisdiction))
    return cur.rowcount


def refresh_canonical_templates(database_url: str) -> int:
    """Refresh canonical NY-STATE+NYC template metadata from maven-demo; return rows updated.

    Bounded and rerunnable (see _REFRESH_SQL). Run AFTER the ETL has updated maven-demo's labor_rules
    and AFTER seed() has inserted any newly-added rule rows.
    """
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            updated = refresh_templates_sql(cur)
        conn.commit()
    print(f"refresh_canonical_templates: updated {updated} {_TARGET_JURISDICTION} template row(s)")
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill/refresh labor_rule_templates from the verified NY rule set")
    parser.add_argument("--database-url", required=True)
    parser.add_argument(
        "--update-canonical", action="store_true",
        help="After seeding, refresh canonical template metadata from the current maven-demo labor_rules "
             "(guarded; preserves structurally-forked/overridden template rows).",
    )
    args = parser.parse_args(argv)
    total = seed(args.database_url)
    if total == 0:
        print("WARNING: no NY rules found to template — did the ETL run first?", file=sys.stderr)
        return 2
    if args.update_canonical:
        refresh_canonical_templates(args.database_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
