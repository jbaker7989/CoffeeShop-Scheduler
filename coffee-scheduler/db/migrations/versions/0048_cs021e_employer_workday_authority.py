"""CS-021e: explicit canonical employer/workday authority for spread-of-hours pricing.

The NY hospitality spread-of-hours premium (12 NYCRR 146-1.6) is owed once per employee per covered
*workday*, counting intervening off-duty time and shifts at ANOTHER location under the SAME covered
employer. Pricing that premium therefore needs two facts the prior scoped-rate prototype inferred
rather than read from an approved source:

* the workday's bounds — the IANA zone and the civil-day boundary within it — which the prototype
  guessed as tenant-zone midnight, and
* the employer that owns each location, so adjacent SAME-employer stores combine into one workday
  while DIFFERENT employers stay separate; the prototype trusted a caller-supplied Proposal field.

This table makes both explicit and tenant-scoped. It is deliberately minimal: per (employer,
location) effective row it records the governing IANA ``zone`` and the explicit ``day_start`` civil
boundary (00:00 for an ordinary midnight workday — stored, never assumed), with a half-open
``[effective_from, effective_to)`` validity and a ``source_ref`` provenance string.

NOT ACTIVATED: no rows are seeded here. The maven-demo ETL does not populate it, so on a fresh or
demo database the table is empty and the spread evaluator finds no authority and stays fail-closed
(NY-SPREAD-10H remains VERIFY). Rows are synthetic/provisioned until a real employer-operations
source is approved; tests seed their own known authority. Writes are locked to the schedule-evidence
provisioning path and ordinary schedule sessions read only, mirroring the CS-021d supervision tables.
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

TABLE = "employer_workday_authority"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE public.{TABLE} (
            tenant_id uuid NOT NULL,
            employer_id text NOT NULL,
            location_id integer NOT NULL,
            zone text NOT NULL CHECK (length(trim(zone)) > 0),
            -- No DEFAULT: provisioning must declare the civil-day boundary explicitly (00:00 for an
            -- ordinary midnight workday), so the authority can never silently choose a boundary.
            day_start time NOT NULL,
            effective_from date NOT NULL,
            effective_to date,
            source_ref text NOT NULL CHECK (length(trim(source_ref)) > 0),
            PRIMARY KEY (tenant_id, employer_id, location_id, effective_from),
            FOREIGN KEY (tenant_id, location_id) REFERENCES public.stores (tenant_id, location_id),
            FOREIGN KEY (tenant_id, employer_id) REFERENCES public.employer_config (tenant_id, employer_id),
            CHECK (effective_to IS NULL OR effective_to > effective_from)
        )
    """)
    # A location belongs to at most one employer on any given day: overlapping effective windows for
    # the same (tenant, location) would make the owning employer ambiguous, which the reader must be
    # able to reject rather than guess. Enforce non-overlap with an exclusion constraint on the
    # half-open validity, so two employers cannot claim the same store on the same day.
    op.execute(f"""
        ALTER TABLE public.{TABLE} ADD CONSTRAINT {TABLE}_location_window_excl
        EXCLUDE USING gist (
            tenant_id WITH =,
            location_id WITH =,
            daterange(effective_from, effective_to, '[)') WITH &&
        )
    """)
    op.execute(f"ALTER TABLE public.{TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"""
        CREATE POLICY tenant_isolation ON public.{TABLE}
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    # Provisioned from the approved employer-operations source; ordinary schedule sessions read only.
    op.execute(f"GRANT SELECT ON public.{TABLE} TO app_ro, app_rw")
    op.execute(f"""
        CREATE TRIGGER open_shift_evidence_write BEFORE INSERT OR UPDATE OR DELETE ON public.{TABLE}
        FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write()
    """)


def downgrade() -> None:
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.{TABLE})
            THEN RAISE EXCEPTION 'Cannot remove employer workday authority with rows present'; END IF;
        END $$
    """)
    op.execute(f"DROP TABLE public.{TABLE}")
