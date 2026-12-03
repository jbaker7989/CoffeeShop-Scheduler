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

# CS-021d/CS-022 demo-scope boundary. NYC-FPC-COVERAGE is VERIFIED in the maven-demo canonical seed
# ONLY — the 2025-12-10 reviewer approval is scoped to that NYC coffee-shop demo. The global
# NY-STATE+NYC template provisions UNRELATED tenants (migration 0016), so it must NOT inherit that
# demo approval: a new tenant must obtain and record its own approval before the rule is VERIFIED.
# The seed therefore copies NYC-FPC-COVERAGE's legal ENCODING (metric/citation/shape) but strips its
# demo verification (status -> VERIFY, verified_on/source_url -> NULL) with a template note. Fail-closed
# is preserved: a new tenant's CS-022 gate reports this rule unverified until that tenant verifies it.
_FPC_RULE = "NYC-FPC-COVERAGE"
_FPC_TEMPLATE_NOTE = (
    "Food Protection Certificate supervisor coverage (NYC Health Code Article 81 §81.15(a)). TEMPLATE "
    "row for new-tenant provisioning: verification is NOT inherited. The maven-demo demo approval "
    "(2025-12-10) is scoped to that seed; each tenant must obtain and record its own approval before this "
    "rule is marked VERIFIED. Stays VERIFY until then."
)

_SEED_SQL = """
INSERT INTO labor_rule_templates (
 jurisdiction, rule_id, rule_category, rule_jurisdiction, wage_order, enforcement,
 applies_age_min, applies_age_max, applies_school_status, applies_day_type,
 applies_season, requires_employer_flag, metric, operator, value_num, value_time,
 value_text, unit, consequence, waivable_by_consent, waiver_doc_required, priority,
 effective_from, effective_to, source_citation, source_url, verification_status,
 verified_on, notes
)
SELECT %(target)s, r.rule_id, r.rule_category, r.jurisdiction, r.wage_order, r.enforcement,
 r.applies_age_min, r.applies_age_max, r.applies_school_status, r.applies_day_type,
 r.applies_season, r.requires_employer_flag, r.metric, r.operator, r.value_num,
 r.value_time, r.value_text, r.unit, r.consequence, r.waivable_by_consent,
 r.waiver_doc_required, r.priority, r.effective_from, r.effective_to, r.source_citation,
 -- Demo-scoped NYC-FPC-COVERAGE approval is NOT propagated to the global template.
 CASE WHEN r.rule_id = %(fpc)s THEN NULL     ELSE r.source_url END,
 CASE WHEN r.rule_id = %(fpc)s THEN 'VERIFY' ELSE r.verification_status END,
 CASE WHEN r.rule_id = %(fpc)s THEN NULL     ELSE r.verified_on END,
 CASE WHEN r.rule_id = %(fpc)s THEN %(fpc_note)s ELSE r.notes END
FROM labor_rules r JOIN tenants t ON t.id = r.tenant_id
WHERE t.slug = 'maven-demo' AND r.jurisdiction = ANY(%(sources)s) AND r.deleted_at IS NULL
ON CONFLICT (jurisdiction, rule_id, effective_from) DO NOTHING
"""

# CS-021 bounded template upgrade.
#
# `_SEED_SQL` only INSERTs (DO NOTHING), so on an EXISTING install the NY-STATE+NYC template rows keep
# their pre-CS-021 metadata even after the ETL upserts maven-demo's labor_rules — new-tenant onboarding
# (migration 0016 provisioning) would then hand out the stale row. A broad "refresh all canonical
# metadata" UPDATE was considered and REMOVED: making it safe would mean encoding exact prior metadata
# and a full NULL-safe comparison for every changed row, and a loose version silently promoted unrelated
# or scope/waiver-forked rows. Instead this is a bounded, exactly-scoped admin step.
#
# CS-021 changed exactly ONE template row in a way that matters for provisioning legality:
# NY-MEAL-EVENING (effective 2026-01-01) VERIFY -> VERIFIED. (The eight rows that stay VERIFY only gained
# blocker `notes`/`source_url` text; they are VERIFY before and after, so a template still carrying the
# old note is informational, not a legality change — those are left to the evidence matrix, not
# auto-backfilled.) This UPDATE promotes only that one known version, and only when the template row is
# still byte-for-byte the pre-CS-021 canonical row: every structural / eligibility / scope / effective
# column must match the current maven-demo canonical (NULL-safe) AND the metadata must equal the exact
# known pre-CS-021 values. So an unrelated rule, a scope/waiver/effective-date fork, a metadata-only
# override, and an already-upgraded row are all left untouched. Idempotent: a second run updates 0 rows.
_CS021_EVENING_RULE = "NY-MEAL-EVENING"
_CS021_EVENING_EFFECTIVE = "2026-01-01"
# Exact pre-CS-021 canonical metadata of the NY-MEAL-EVENING template row (the promotion guard).
_CS021_PRIOR_META = {
    "verification_status": "VERIFY", "source_url": "https://dol.ny.gov/",
    "source_citation": "NY Labor Law §162", "notes": "Confirm window",  # § = section sign
}
_CS021_UPGRADE_SQL = """
UPDATE labor_rule_templates t
SET verification_status = r.verification_status,
    verified_on        = r.verified_on,
    source_citation    = r.source_citation,
    source_url         = r.source_url,
    notes              = r.notes
FROM labor_rules r JOIN tenants ten ON ten.id = r.tenant_id
WHERE ten.slug = %(slug)s AND r.deleted_at IS NULL
  AND t.jurisdiction = %(target)s
  AND t.rule_id = %(rule_id)s AND r.rule_id = %(rule_id)s
  AND t.effective_from = %(effective_from)s::date AND r.effective_from = %(effective_from)s::date
  -- Full structural / eligibility / scope / effective identity vs current canonical (NULL-safe).
  AND t.rule_category        IS NOT DISTINCT FROM r.rule_category
  AND t.rule_jurisdiction    IS NOT DISTINCT FROM r.jurisdiction
  AND t.wage_order           IS NOT DISTINCT FROM r.wage_order
  AND t.enforcement          IS NOT DISTINCT FROM r.enforcement
  AND t.applies_age_min      IS NOT DISTINCT FROM r.applies_age_min
  AND t.applies_age_max      IS NOT DISTINCT FROM r.applies_age_max
  AND t.applies_school_status IS NOT DISTINCT FROM r.applies_school_status
  AND t.applies_day_type     IS NOT DISTINCT FROM r.applies_day_type
  AND t.applies_season       IS NOT DISTINCT FROM r.applies_season
  AND t.requires_employer_flag IS NOT DISTINCT FROM r.requires_employer_flag
  AND t.metric               IS NOT DISTINCT FROM r.metric
  AND t.operator             IS NOT DISTINCT FROM r.operator
  AND t.value_num            IS NOT DISTINCT FROM r.value_num
  AND t.value_time           IS NOT DISTINCT FROM r.value_time
  AND t.value_text           IS NOT DISTINCT FROM r.value_text
  AND t.unit                 IS NOT DISTINCT FROM r.unit
  AND t.consequence          IS NOT DISTINCT FROM r.consequence
  AND t.waivable_by_consent  IS NOT DISTINCT FROM r.waivable_by_consent
  AND t.waiver_doc_required  IS NOT DISTINCT FROM r.waiver_doc_required
  AND t.priority             IS NOT DISTINCT FROM r.priority
  AND t.effective_to         IS NOT DISTINCT FROM r.effective_to
  -- Exact known pre-CS-021 metadata guard (skips overrides, already-upgraded, and intermediate states).
  AND t.verification_status = %(prior_status)s
  AND t.verified_on IS NULL
  AND t.source_url = %(prior_url)s
  AND t.source_citation IS NOT DISTINCT FROM %(prior_citation)s
  AND t.notes IS NOT DISTINCT FROM %(prior_notes)s
"""


# Round 3 structural protection: on an existing install, the NYC-FWW-CLOPEN template row may still carry
# the stale `waivable_by_consent = TRUE`. CS-021 set the canonical row FALSE so a generic consent waiver
# cannot waive the clopening rest-rule (the engine also treats only `NYC-FWW-CLOPEN` as
# non-waivable-by-consent regardless, so this is data hygiene, not the primary protection). This bounded
# UPDATE flips ONLY that one field, and ONLY when the template row's known prior value is TRUE and every
# structural / eligibility / scope / effective column still matches the current canonical (NULL-safe,
# excluding the waiver field). Metadata (status/verified_on/source/notes) is NOT touched, so overrides and
# history are preserved; a forked structure is skipped; idempotent (a FALSE row no longer matches).
_CS021_CLOPEN_RULE = "NYC-FWW-CLOPEN"
_CS021_CLOPEN_EFFECTIVE = "2026-01-01"
_CS021_CLOPEN_WAIVER_SQL = """
UPDATE labor_rule_templates t
SET waivable_by_consent = false
FROM labor_rules r JOIN tenants ten ON ten.id = r.tenant_id
WHERE ten.slug = %(slug)s AND r.deleted_at IS NULL
  AND t.jurisdiction = %(target)s
  AND t.rule_id = %(rule_id)s AND r.rule_id = %(rule_id)s
  AND t.effective_from = %(effective_from)s::date AND r.effective_from = %(effective_from)s::date
  AND t.waivable_by_consent IS TRUE    -- known stale prior value
  AND r.waivable_by_consent IS FALSE   -- canonical is now protected
  -- full structural / eligibility / scope / effective identity vs canonical (NULL-safe), excluding the waiver field:
  AND t.rule_category        IS NOT DISTINCT FROM r.rule_category
  AND t.rule_jurisdiction    IS NOT DISTINCT FROM r.jurisdiction
  AND t.wage_order           IS NOT DISTINCT FROM r.wage_order
  AND t.enforcement          IS NOT DISTINCT FROM r.enforcement
  AND t.applies_age_min      IS NOT DISTINCT FROM r.applies_age_min
  AND t.applies_age_max      IS NOT DISTINCT FROM r.applies_age_max
  AND t.applies_school_status IS NOT DISTINCT FROM r.applies_school_status
  AND t.applies_day_type     IS NOT DISTINCT FROM r.applies_day_type
  AND t.applies_season       IS NOT DISTINCT FROM r.applies_season
  AND t.requires_employer_flag IS NOT DISTINCT FROM r.requires_employer_flag
  AND t.metric               IS NOT DISTINCT FROM r.metric
  AND t.operator             IS NOT DISTINCT FROM r.operator
  AND t.value_num            IS NOT DISTINCT FROM r.value_num
  AND t.value_time           IS NOT DISTINCT FROM r.value_time
  AND t.value_text           IS NOT DISTINCT FROM r.value_text
  AND t.unit                 IS NOT DISTINCT FROM r.unit
  AND t.consequence          IS NOT DISTINCT FROM r.consequence
  AND t.waiver_doc_required  IS NOT DISTINCT FROM r.waiver_doc_required
  AND t.priority             IS NOT DISTINCT FROM r.priority
  AND t.effective_to         IS NOT DISTINCT FROM r.effective_to
"""


def upgrade_cs021_templates(cur, *, source_slug: str = "maven-demo",
                            target_jurisdiction: str = _TARGET_JURISDICTION) -> int:
    """Promote the one CS-021-affected template version (NY-MEAL-EVENING) on an open cursor.

    Bounded, guarded, idempotent (see _CS021_UPGRADE_SQL). `source_slug`/`target_jurisdiction` are
    parameters only so tests can exercise it in isolation; production uses the canonical values.
    Returns the number of template rows promoted (0 or 1).
    """
    cur.execute(_CS021_UPGRADE_SQL, {
        "slug": source_slug, "target": target_jurisdiction,
        "rule_id": _CS021_EVENING_RULE, "effective_from": _CS021_EVENING_EFFECTIVE,
        "prior_status": _CS021_PRIOR_META["verification_status"],
        "prior_url": _CS021_PRIOR_META["source_url"],
        "prior_citation": _CS021_PRIOR_META["source_citation"],
        "prior_notes": _CS021_PRIOR_META["notes"],
    })
    return cur.rowcount


def upgrade_cs021_clopen_waiver(cur, *, source_slug: str = "maven-demo",
                                target_jurisdiction: str = _TARGET_JURISDICTION) -> int:
    """Flip the NYC-FWW-CLOPEN template's stale waivable_by_consent TRUE->FALSE. Returns rows changed (0/1).

    Bounded, guarded, idempotent (see _CS021_CLOPEN_WAIVER_SQL). Parameters only for test isolation.
    """
    cur.execute(_CS021_CLOPEN_WAIVER_SQL, {
        "slug": source_slug, "target": target_jurisdiction,
        "rule_id": _CS021_CLOPEN_RULE, "effective_from": _CS021_CLOPEN_EFFECTIVE,
    })
    return cur.rowcount


def apply_cs021_template_upgrade(database_url: str) -> int:
    """Admin step: run the bounded CS-021 template upgrades and commit. Returns total rows changed.

    Run AFTER the ETL has upserted maven-demo's labor_rules (so canonical shows the round-2/3 state) and
    AFTER seed() has inserted any newly-added rule rows. Covers the NY-MEAL-EVENING promotion and the
    NYC-FWW-CLOPEN waiver-guard structural protection.
    """
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            promoted = upgrade_cs021_templates(cur)
            clopen = upgrade_cs021_clopen_waiver(cur)
        conn.commit()
    print(f"apply_cs021_template_upgrade: promoted {promoted}, clopen waiver-guarded {clopen} "
          f"{_TARGET_JURISDICTION} template row(s)")
    return promoted + clopen


def seed(database_url: str) -> int:
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(_SEED_SQL, {
                "target": _TARGET_JURISDICTION, "sources": list(_SOURCE_JURISDICTIONS),
                "fpc": _FPC_RULE, "fpc_note": _FPC_TEMPLATE_NOTE,
            })
            inserted = cur.rowcount
            total = cur.execute(
                "SELECT count(*) FROM labor_rule_templates WHERE jurisdiction = %s",
                (_TARGET_JURISDICTION,),
            ).fetchone()[0]
        conn.commit()
    print(f"seed_rule_templates: inserted {inserted}, {_TARGET_JURISDICTION} template now has {total} rules")
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill labor_rule_templates from the verified NY rule set")
    parser.add_argument("--database-url", required=True)
    parser.add_argument(
        "--cs021-template-upgrade", action="store_true",
        help="After seeding, run the bounded CS-021 template upgrades: promote ONLY the NY-MEAL-EVENING "
             "(2026-01-01) row (exact pre-CS-021 canonical match + known prior metadata), and flip the "
             "stale NYC-FWW-CLOPEN waivable_by_consent TRUE->FALSE (known prior + structural match). Both "
             "preserve unrelated rows, forks, overrides and history. Idempotent.",
    )
    args = parser.parse_args(argv)
    total = seed(args.database_url)
    if total == 0:
        print("WARNING: no NY rules found to template — did the ETL run first?", file=sys.stderr)
        return 2
    if args.cs021_template_upgrade:
        apply_cs021_template_upgrade(args.database_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
