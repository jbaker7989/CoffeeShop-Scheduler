"""Read-only correction-review actor check.

Revision ID: 0063
Revises: 0061
"""

from alembic import op

revision = "0063"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.attendance_manager(p_actor uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT EXISTS (
                SELECT 1 FROM public.tenant_users
                WHERE tenant_id = public.app_current_tenant() AND id = p_actor
                  AND is_active AND role IN ('owner', 'manager')
            )
        $$;
        REVOKE ALL ON FUNCTION public.attendance_manager(uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.attendance_manager(uuid) TO app_ro, app_rw;
        CREATE FUNCTION public.lock_attendance_timezone() RETURNS text
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT timezone FROM public.tenants WHERE id = public.app_current_tenant() FOR SHARE
        $$;
        REVOKE ALL ON FUNCTION public.lock_attendance_timezone() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.lock_attendance_timezone() TO app_rw;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.lock_attendance_timezone(); DROP FUNCTION public.attendance_manager(uuid)")
