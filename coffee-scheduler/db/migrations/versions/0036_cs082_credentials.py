"""Track dated employee credentials and backfill legacy food-protection holders.

Revision ID: 0036
Revises: 0035
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.employee_credentials (
            tenant_id uuid NOT NULL,
            employee_id integer NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            credential_type text NOT NULL CHECK (credential_type IN ('food_protection', 'minor_work_permit')),
            valid_from date NOT NULL,
            valid_to date,
            document_reference text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, employee_id, id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            CHECK (valid_to IS NULL OR valid_from < valid_to),
            CONSTRAINT employee_credentials_no_overlap EXCLUDE USING gist (
                tenant_id WITH =,
                employee_id WITH =,
                credential_type WITH =,
                daterange(valid_from, COALESCE(valid_to, 'infinity'::date), '[)') WITH &&
            )
        )
    """)
    # Alembic runs with cross-tenant access. Fail the data step if RLS would filter the source rows.
    op.execute("SET LOCAL row_security = off")
    # The roster has no verified work-permit source. Minor eligibility depends on entered permits.
    op.execute("""
        INSERT INTO public.employee_credentials (tenant_id, employee_id, credential_type, valid_from)
        SELECT tenant_id, employee_id, 'food_protection', DATE '0001-01-01'
        FROM public.employees WHERE food_protection_cert IS TRUE
    """)
    op.execute("SET LOCAL row_security = on")
    op.execute("ALTER TABLE public.employee_credentials ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.employee_credentials FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.employee_credentials
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("""
        CREATE POLICY employee_self_scope ON public.employee_credentials AS RESTRICTIVE FOR SELECT TO app_employee
        USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
    """)
    op.execute("GRANT SELECT ON public.employee_credentials TO app_ro, app_employee")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.employee_credentials TO app_rw")


def downgrade() -> None:
    op.execute("DROP TABLE public.employee_credentials")
