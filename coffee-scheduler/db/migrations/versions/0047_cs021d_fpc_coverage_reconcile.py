"""CS-021d / CS-022: reconcile the maven-demo canonical NYC-FPC-COVERAGE seed (populated upgrade).

On a legacy POPULATED database (seeded before the CS-021d/CS-022 approval), this promotes the
maven-demo canonical rows to the approved state that a FRESH seed now produces directly from the
workbook/ETL, so both paths converge byte-for-byte:

* labor_rules ``NYC-FPC-COVERAGE`` (maven-demo): legacy ``metric='certified_staff_on_site'`` / VERIFY /
  no evidence -> the exact runtime supervision shape ``supervising_certified_staff_on_site`` /
  ``VERIFIED`` (approved 2025-12-10, NYC Health Code Article 81 §81.15(a)); and
* coverage_rules ``COV-FPC`` (maven-demo): unbounded validity -> the supported demo window
  ``[2026-01-01,)`` (F26.ac11), so it reconciles against the verified rule with no pre-window date gap.

TIGHTLY SCOPED and FORK-SAFE: each UPDATE matches ONLY the maven-demo tenant and the exact row, and
only while it carries the FULL immutable signature — not just the evidence fields that change, but also
the meaning/scope/threshold/effective fields that must NOT (labor: rule_category, jurisdiction, wage
order, enforcement, applicability filters, operator/value/unit threshold, consequence, waiver flags,
priority, effective_from/to; coverage: description, value, basis, unit — the LAW marker/link). So a
tenant/operator fork that changed any of those, and an already-upgraded row, are skipped, and the step
is idempotent (a second run touches 0 rows). The demo approval is NOT propagated to other tenants or to
the global labor_rule_templates. On a FRESH database the tables are empty when this runs, so it is a
no-op and the ETL loads the approved state itself.

Reversible: downgrade restores the exact legacy signature, guarded on the full approved signature.
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

SLUG = "maven-demo"
LABOR_RULE = "NYC-FPC-COVERAGE"
COVERAGE_RULE = "COV-FPC"
VERIFIED_ON = "2025-12-10"
DEMO_WINDOW_START = "2026-01-01"

LEGACY_METRIC = "certified_staff_on_site"
LEGACY_CITATION = "NYC Health Code Art. 81"
LEGACY_NOTES = (
    "BLOCKER (CS-021): NYC Health Code Art. 81 (s81.15) requires a Food Protection Certificate-holding "
    "SUPERVISOR on the premises and supervising during ALL hours of operation. The engine checks only "
    ">=1 cert-holder in the evaluated crew (not the supervisor role, not continuous open-hours coverage; "
    "that staffed-hour model is the solver's COV-FPC assumption, distinct from the statute). The F26/CS-022 "
    "coverage<->law gate stays fail-closed while this is VERIFY. Stays VERIFY."
)

NEW_METRIC = "supervising_certified_staff_on_site"
NEW_CITATION = "NYC Health Code Article 81 §81.15(a)"
NEW_URL = "https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article81.pdf#page=19"
NEW_NOTES = (
    "VERIFIED (CS-021d / CS-022): NYC Health Code Article 81 §81.15(a) — a Food Protection "
    "Certificate-holding supervisor must supervise on the premises during hours of operation. "
    "The citation and the EXACT runtime rule shape (supervising_certified_staff_on_site >= 1 "
    "HEADCOUNT, HARD, NYC) are approved for the maven-demo canonical seed (approved 2025-12-10); "
    "the CS-022 coverage<->law gate reconciles this shape. effective_from is scoped to the "
    "supported NYC coffee-shop demo operating window (demo data begins 2026-01-01) and is NOT an "
    "assertion of the statute's enactment date; the COV-FPC coverage window carries the same demo "
    "window (F26.ac11). This verifies the citation and rule shape ONLY — it does not assert a "
    "trusted runtime producer of actual on-site supervision duty (that operational producer "
    "remains unconfirmed; see CS-021d)."
)

# The maven-demo NYC-FPC-COVERAGE row's full meaning/scope/threshold/effective signature. These fields
# are IMMUTABLE across the promotion (only metric + the verification-evidence fields change), so both
# directions guard on them NULL-safely: a tenant/operator fork that changed the jurisdiction, effective
# dates, enforcement, threshold (operator/value/unit), applicability filters, priority, category, wage
# order, consequence or waiver flags is NOT the canonical row and is preserved untouched.
_IMMUTABLE_CANON = dict(
    rule_category="staffing", jurisdiction="NYC", wage_order="ALL", enforcement="HARD",
    applies_school_status="ANY", applies_day_type="ANY", operator=">=", value_num="1",
    value_text="Food Protection Certificate holder", unit="HEADCOUNT",
    consequence="Solver infeasible if any open hour lacks a holder", priority="90",
    effective_from=DEMO_WINDOW_START,
)
_LABOR_SIGNATURE_GUARD = """
       AND r.rule_category         IS NOT DISTINCT FROM :rule_category
       AND r.jurisdiction          IS NOT DISTINCT FROM :jurisdiction
       AND r.wage_order            IS NOT DISTINCT FROM :wage_order
       AND r.enforcement           IS NOT DISTINCT FROM :enforcement
       AND r.applies_age_min       IS NULL
       AND r.applies_age_max       IS NULL
       AND r.applies_school_status IS NOT DISTINCT FROM :applies_school_status
       AND r.applies_day_type      IS NOT DISTINCT FROM :applies_day_type
       AND r.applies_season        IS NULL
       AND r.requires_employer_flag IS NULL
       AND r.operator              IS NOT DISTINCT FROM :operator
       AND r.value_num             IS NOT DISTINCT FROM CAST(:value_num AS numeric)
       AND r.value_time            IS NULL
       AND r.value_text            IS NOT DISTINCT FROM :value_text
       AND r.unit                  IS NOT DISTINCT FROM :unit
       AND r.consequence           IS NOT DISTINCT FROM :consequence
       AND r.waivable_by_consent   IS FALSE
       AND r.waiver_doc_required   IS NULL
       AND r.priority              IS NOT DISTINCT FROM CAST(:priority AS integer)
       AND r.effective_from        IS NOT DISTINCT FROM CAST(:effective_from AS date)
       AND r.effective_to          IS NULL
"""

_PROMOTE_LABOR = sa.text("""
    UPDATE labor_rules r
       SET metric = :new_metric,
           verification_status = 'VERIFIED',
           verified_on = CAST(:verified_on AS date),
           source_citation = :new_citation,
           source_url = :new_url,
           notes = :new_notes
      FROM tenants t
     WHERE t.id = r.tenant_id
       AND t.slug = :slug
       AND r.rule_id = :rule_id
       AND r.deleted_at IS NULL
       AND r.metric = :legacy_metric
       AND r.verification_status = 'VERIFY'
       AND r.verified_on IS NULL
       AND r.source_url IS NULL
       AND r.source_citation = :legacy_citation
       AND r.notes = :legacy_notes
""" + _LABOR_SIGNATURE_GUARD)

_REVERT_LABOR = sa.text("""
    UPDATE labor_rules r
       SET metric = :legacy_metric,
           verification_status = 'VERIFY',
           verified_on = NULL,
           source_citation = :legacy_citation,
           source_url = NULL,
           notes = :legacy_notes
      FROM tenants t
     WHERE t.id = r.tenant_id
       AND t.slug = :slug
       AND r.rule_id = :rule_id
       AND r.deleted_at IS NULL
       AND r.metric = :new_metric
       AND r.verification_status = 'VERIFIED'
       AND r.verified_on = CAST(:verified_on AS date)
       AND r.source_url = :new_url
       AND r.source_citation = :new_citation
       AND r.notes = :new_notes
""" + _LABOR_SIGNATURE_GUARD)

# COV-FPC's meaning fields (the LAW marker/link, requirement value and unit). They are identical in the
# bounded and unbounded states, so both directions guard on them: a fork that altered the coverage
# description or basis (e.g. re-homed the LAW link or re-stated the requirement) keeps its own window.
COVERAGE_DESCRIPTION = "Food Protection Certificate holder (law — see labor rules NYC-FPC-COVERAGE)"
COVERAGE_VALUE = "1"
COVERAGE_BASIS = "LAW (reference)"
COVERAGE_UNIT = "HEADCOUNT"
_COVERAGE_MEANING_GUARD = """
       AND c.description IS NOT DISTINCT FROM :cov_description
       AND c.value       IS NOT DISTINCT FROM :cov_value
       AND c.basis       IS NOT DISTINCT FROM :cov_basis
       AND c.unit        IS NOT DISTINCT FROM :cov_unit
"""

_BOUND_COVERAGE = sa.text("""
    UPDATE coverage_rules c
       SET validity = daterange(CAST(:demo_start AS date), NULL, '[)')
      FROM tenants t
     WHERE t.id = c.tenant_id
       AND t.slug = :slug
       AND c.rule_id = :cov_rule
       AND c.deleted_at IS NULL
       AND c.validity = daterange(NULL, NULL, '[)')
""" + _COVERAGE_MEANING_GUARD)

_UNBOUND_COVERAGE = sa.text("""
    UPDATE coverage_rules c
       SET validity = daterange(NULL, NULL, '[)')
      FROM tenants t
     WHERE t.id = c.tenant_id
       AND t.slug = :slug
       AND c.rule_id = :cov_rule
       AND c.deleted_at IS NULL
       AND c.validity = daterange(CAST(:demo_start AS date), NULL, '[)')
""" + _COVERAGE_MEANING_GUARD)

_LABOR_PARAMS = dict(
    slug=SLUG, rule_id=LABOR_RULE, verified_on=VERIFIED_ON,
    legacy_metric=LEGACY_METRIC, legacy_citation=LEGACY_CITATION, legacy_notes=LEGACY_NOTES,
    new_metric=NEW_METRIC, new_citation=NEW_CITATION, new_url=NEW_URL, new_notes=NEW_NOTES,
    **_IMMUTABLE_CANON,
)
_COVERAGE_PARAMS = dict(
    slug=SLUG, cov_rule=COVERAGE_RULE, demo_start=DEMO_WINDOW_START,
    cov_description=COVERAGE_DESCRIPTION, cov_value=COVERAGE_VALUE,
    cov_basis=COVERAGE_BASIS, cov_unit=COVERAGE_UNIT,
)


def upgrade() -> None:
    op.get_bind().execute(_PROMOTE_LABOR, _LABOR_PARAMS)
    op.get_bind().execute(_BOUND_COVERAGE, _COVERAGE_PARAMS)


def downgrade() -> None:
    op.get_bind().execute(_UNBOUND_COVERAGE, _COVERAGE_PARAMS)
    op.get_bind().execute(_REVERT_LABOR, _LABOR_PARAMS)
