"""Store approved, effective-dated minor equipment classifications (CS-021j).

Replaces the synthetic in-code device map with a tenant-scoped catalog. Each record names a device
key, the operation it was reviewed for, its reviewed equipment paragraph (29 CFR §570.34(i) for
PERMITTED, §570.33(e) for RESTRICTED), an authoritative source URL and an approval reference, for a half-open
``[effective_from, effective_to)`` period. A GiST exclusion forbids overlapping periods for one key.

Only ``equipment_catalog_ops`` writes: it may add records and close an open version once. Corrections
are new versions, so history is never rewritten. Scheduling roles read only. No classification has an
approval record yet, so the migration seeds nothing and ``FED-MINOR-1415-OCCUPATION`` stays VERIFY
(see docs/sdd-cs021j.md).
"""

from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

KEY = r"^[a-z0-9]+(_[a-z0-9]+)*$"
# Printable ASCII, 1-120 chars, no leading/trailing whitespace. ``btrim`` trims only spaces, so it
# would let a tab- or newline-only reference through; this pattern rejects every whitespace-only value.
APPROVAL = r"^[!-~]([ -~]{0,118}[!-~])?$"
# Every stored date must round-trip to Python's ``datetime.date`` (years 1-9999); PostgreSQL accepts
# far wider dates, and loading one would raise DataError while building the snapshot.
# Must equal compliance.equipment_catalog.SOURCE_URL_PATTERN (a unit test pins the two together). The
# old ``[^[:space:]]*`` path class accepted control characters such as U+001F.
SOURCE_URL = r"^https://(www\.ecfr\.gov|www\.dol\.gov|www\.federalregister\.gov)/[!-~]*$"
DATE_RANGE = "BETWEEN DATE '0001-01-01' AND DATE '9999-12-31'"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE public.minor_equipment_classifications (
            tenant_id uuid NOT NULL REFERENCES public.tenants (id),
            classification_id uuid NOT NULL DEFAULT gen_random_uuid(),
            equipment_key text NOT NULL CHECK (length(equipment_key) <= 64 AND equipment_key ~ '{KEY}'),
            operation_code text NOT NULL CHECK (length(operation_code) <= 64 AND operation_code ~ '{KEY}'),
            classification text NOT NULL CHECK (classification IN ('PERMITTED', 'RESTRICTED')),
            cfr_citation text NOT NULL,
            source_url text NOT NULL,
            approval_reference text NOT NULL CHECK (approval_reference ~ '{APPROVAL}'),
            approved_on date NOT NULL CHECK (isfinite(approved_on) AND approved_on {DATE_RANGE}),
            effective_from date NOT NULL CHECK (isfinite(effective_from) AND effective_from {DATE_RANGE}),
            effective_to date CHECK (
                effective_to IS NULL
                OR (isfinite(effective_to) AND effective_to {DATE_RANGE} AND effective_to > effective_from)
            ),
            PRIMARY KEY (tenant_id, classification_id),
            -- Only the reviewed equipment paragraphs may classify a device: §570.34(i) (kitchen machines
            -- such as coffee grinders and automatic coffee machines) for PERMITTED and §570.33(e)
            -- (power-driven machinery) for RESTRICTED. A broad, unrelated exception such as §570.34(a)
            -- office work cannot clear a device, and a prohibition's paragraph cannot clear one either.
            -- Same rule as compliance.equipment_catalog.SOURCE_URL_PATTERN: printable, non-space ASCII
            -- after an allow-listed host, so no control character (C0, DEL, C1) can be stored.
            CONSTRAINT minor_equipment_source_url_wellformed CHECK (source_url ~ '{SOURCE_URL}'),
            CONSTRAINT minor_equipment_citation_matches_class CHECK (
                (classification = 'PERMITTED' AND cfr_citation = '29 CFR 570.34(i)')
                OR (classification = 'RESTRICTED' AND cfr_citation = '29 CFR 570.33(e)')
            ),
            CONSTRAINT minor_equipment_no_overlap EXCLUDE USING gist (
                tenant_id WITH =, equipment_key WITH =,
                daterange(effective_from, effective_to, '[)') WITH &&
            )
        );
        ALTER TABLE public.minor_equipment_classifications ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.minor_equipment_classifications FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON public.minor_equipment_classifications
            USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant());

        CREATE ROLE equipment_catalog_ops NOLOGIN;
        GRANT USAGE ON SCHEMA public TO equipment_catalog_ops;
        GRANT SELECT ON public.minor_equipment_classifications TO app_ro, app_rw;
        GRANT SELECT, INSERT ON public.minor_equipment_classifications TO equipment_catalog_ops;
        GRANT UPDATE (effective_to) ON public.minor_equipment_classifications TO equipment_catalog_ops;

        -- History is append-only: the only permitted change closes an open version once. Reopening,
        -- moving an end date or editing any other column (possible for the owner) is refused, so a
        -- past shift always resolves against the decision that was in force for it.
        CREATE FUNCTION public.minor_equipment_close_only() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.effective_to IS NOT NULL OR NEW.effective_to IS NULL
               OR (to_jsonb(NEW) - 'effective_to') IS DISTINCT FROM (to_jsonb(OLD) - 'effective_to') THEN
                RAISE EXCEPTION 'minor equipment classifications can only close an open version';
            END IF;
            RETURN NEW;
        END;
        $$;
        REVOKE ALL ON FUNCTION public.minor_equipment_close_only() FROM PUBLIC;
        CREATE TRIGGER minor_equipment_close_only BEFORE UPDATE ON public.minor_equipment_classifications
            FOR EACH ROW EXECUTE FUNCTION public.minor_equipment_close_only();
        CREATE TRIGGER minor_equipment_evidence_write
            BEFORE INSERT OR UPDATE OR DELETE ON public.minor_equipment_classifications
            FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.minor_equipment_classifications) THEN
                RAISE EXCEPTION 'Cannot remove recorded minor equipment classifications';
            END IF;
        END $$;
        REVOKE ALL ON public.minor_equipment_classifications FROM app_ro, app_rw, equipment_catalog_ops;
        DROP TABLE public.minor_equipment_classifications;
        DROP FUNCTION public.minor_equipment_close_only();
        REVOKE USAGE ON SCHEMA public FROM equipment_catalog_ops;
        DROP ROLE equipment_catalog_ops;
    """)
