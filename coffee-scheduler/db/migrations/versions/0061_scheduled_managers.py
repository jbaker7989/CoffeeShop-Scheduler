"""Filter the unscheduled-clock-in approver list to managers scheduled on the clock-in day.

Replaces ``list_tenant_managers()`` (every active manager) with ``list_scheduled_managers(day)``: only
active managers/owners whose linked employee has a (non-deleted) shift assignment on that venue-local
day, so an employee can only route an unscheduled clock-in to a manager actually working that day.
"""

from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DROP FUNCTION IF EXISTS public.list_tenant_managers();

        CREATE FUNCTION public.list_scheduled_managers(p_day date)
        RETURNS TABLE (id uuid, email text, role text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT DISTINCT u.id, u.email::text, u.role
            FROM public.tenant_users u
            JOIN public.shift_assignments a
              ON a.tenant_id = u.tenant_id AND a.employee_id = u.employee_id AND a.deleted_at IS NULL
            JOIN public.shifts s
              ON (s.tenant_id, s.shift_id) = (a.tenant_id, a.shift_id) AND s.deleted_at IS NULL
            JOIN public.tenants t ON t.id = u.tenant_id
            WHERE u.tenant_id = public.app_current_tenant()
              AND u.role IN ('owner', 'manager') AND u.is_active AND u.employee_id IS NOT NULL
              AND (s.start_at AT TIME ZONE t.timezone)::date = p_day
            ORDER BY u.email::text
        $$;
        REVOKE ALL ON FUNCTION public.list_scheduled_managers(date) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.list_scheduled_managers(date) TO app_employee, app_ro, app_rw;
    """)


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION IF EXISTS public.list_scheduled_managers(date);

        CREATE FUNCTION public.list_tenant_managers()
        RETURNS TABLE (id uuid, email text, role text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT u.id, u.email::text, u.role
            FROM public.tenant_users u
            WHERE u.tenant_id = public.app_current_tenant()
              AND u.role IN ('owner', 'manager') AND u.is_active
            ORDER BY u.email
        $$;
        REVOKE ALL ON FUNCTION public.list_tenant_managers() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.list_tenant_managers() TO app_employee, app_ro, app_rw;
    """)
