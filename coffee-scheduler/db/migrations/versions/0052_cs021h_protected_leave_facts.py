"""Trusted protected-leave facts (CS-021h): a cause-free, tenant-scoped canonical authority.

The call-out / coverage workflow derives the NYC-ESSTA-NO-REPLACE ``protected_leave`` signal from
this relation (``api/leave_cover.py``), never from request input. The table is deliberately
CAUSE-FREE: it stores only the effective-dated protected / ordinary / unknown classification and its
system lineage (source + version), never the sensitive leave reason or any medical detail, so no
reader can leak why a leave is protected.

Trust boundary. No application role is granted any write privilege — authoritative facts are
reconciled out of band by a restricted authority, so no request and no app session can forge one.
Classifications are privacy-sensitive (knowing a leave is "protected" implies the protected
category), so no app role may SELECT the base table either; reads go only through the restricted
``read_protected_leave_facts`` accessor, which re-enforces tenant isolation and is EXECUTE-able only
by the role the self-cover integration actually uses (``app_rw``). The canonical rule stays VERIFY;
this migration provisions the source relation but does not promote the rule.

Revision ID: 0049
Revises: 0048
"""

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.protected_leave_facts (
            tenant_id uuid NOT NULL,
            employee_id integer NOT NULL,
            classification text NOT NULL
                CHECK (classification IN ('protected', 'ordinary', 'unknown')),
            effective_start timestamptz NOT NULL,
            effective_end timestamptz NOT NULL,
            source text NOT NULL,
            source_version text NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, employee_id, effective_start, classification),
            CONSTRAINT protected_leave_facts_interval CHECK (effective_end > effective_start),
            CONSTRAINT protected_leave_facts_employee_fk
                FOREIGN KEY (tenant_id, employee_id)
                REFERENCES public.employees (tenant_id, employee_id)
        )
    """)
    op.execute("ALTER TABLE public.protected_leave_facts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.protected_leave_facts FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.protected_leave_facts
        USING (tenant_id = app_current_tenant()) WITH CHECK (tenant_id = app_current_tenant())
    """)
    # No GRANTs on the base table: app roles have neither read nor write access. Reads flow only
    # through the restricted accessor below.

    # Restricted accessor: a tenant + employee + interval reader. SECURITY DEFINER runs as the owner
    # (bypassing RLS), so it re-enforces tenant isolation with an explicit app_current_tenant()
    # predicate; a NULL (unset) context yields zero rows. EXECUTE is limited to the integration role.
    op.execute("""
        CREATE FUNCTION public.read_protected_leave_facts(
            p_employee_id integer, p_start timestamptz, p_end timestamptz
        )
        RETURNS TABLE (
            classification text, effective_start timestamptz, effective_end timestamptz,
            source text, source_version text
        )
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            SELECT classification, effective_start, effective_end, source, source_version
            FROM public.protected_leave_facts
            WHERE tenant_id = public.app_current_tenant()
              AND employee_id = p_employee_id
              AND effective_start < p_end
              AND effective_end > p_start
            ORDER BY effective_start
        $$
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION public.read_protected_leave_facts(integer, timestamptz, timestamptz) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.read_protected_leave_facts(integer, timestamptz, timestamptz) TO app_rw"
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.protected_leave_facts) THEN
                RAISE EXCEPTION 'Cannot remove retained protected-leave evidence';
            END IF;
        END $$;
    """)
    op.execute("DROP FUNCTION public.read_protected_leave_facts(integer, timestamptz, timestamptz)")
    op.execute("DROP TABLE public.protected_leave_facts")
