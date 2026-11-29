"""Add effective-dated employee availability under self-scoped RLS.

Revision ID: 0028
Revises: 0027
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.employee_availability (
            tenant_id uuid NOT NULL,
            employee_id integer NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            day_of_week smallint NOT NULL CHECK (day_of_week BETWEEN 0 AND 6),
            start_minute integer NOT NULL,
            end_minute integer NOT NULL,
            is_available boolean NOT NULL DEFAULT true,
            effective_from date NOT NULL,
            effective_to date,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, employee_id, id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            CHECK (0 <= start_minute AND start_minute < end_minute AND end_minute <= 1440),
            CHECK (effective_to IS NULL OR effective_from < effective_to),
            CONSTRAINT employee_availability_no_overlap EXCLUDE USING gist (
                tenant_id WITH =, employee_id WITH =, day_of_week WITH =,
                (int4range(start_minute, end_minute, '[)')) WITH &&,
                (daterange(effective_from, effective_to, '[)')) WITH &&
            )
        )
    """)
    op.execute("ALTER TABLE public.employee_availability ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.employee_availability FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.employee_availability
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("""
        CREATE POLICY employee_self_scope ON public.employee_availability
        AS RESTRICTIVE TO app_employee
        USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
        WITH CHECK (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
    """)
    op.execute("GRANT SELECT ON public.employee_availability TO app_ro")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.employee_availability TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.employee_availability TO app_employee")

    # Replacing a span can remove windows. Keep raw DELETE off the employee role and
    # enforce both identity axes even if the function owner bypasses RLS.
    op.execute("""
        CREATE FUNCTION public.employee_remove_availability(p_from date, p_to date)
        RETURNS SETOF public.employee_availability
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            DELETE FROM public.employee_availability
            WHERE tenant_id = public.app_current_tenant()
              AND employee_id = public.app_current_employee()
              AND p_from IS NOT NULL AND (p_to IS NULL OR p_from < p_to)
              AND daterange(effective_from, effective_to, '[)') && daterange(p_from, p_to, '[)')
            RETURNING *
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_remove_availability(date, date) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_remove_availability(date, date) TO app_employee")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.employee_remove_availability(date, date)")
    op.execute("DROP TABLE public.employee_availability")
