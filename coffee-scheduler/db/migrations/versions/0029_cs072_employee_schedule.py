"""Filter employee schedules to the latest live publication and expose its timezone.

Revision ID: 0029
Revises: 0028
"""

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def _replace_schedule(*, live_only: bool) -> None:
    # Match the manager's publication ordering even if the newest roster has
    # no assignment for this employee. The definer must enforce soft deletes.
    live_publication = """
              AND a.deleted_at IS NULL
              AND sh.deleted_at IS NULL
              AND s.deleted_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM public.schedules newer
                  WHERE newer.tenant_id = s.tenant_id
                    AND newer.location_id IS NOT DISTINCT FROM s.location_id
                    AND newer.week_start = s.week_start
                    AND newer.status = 'published'
                    AND newer.deleted_at IS NULL
                    AND (newer.created_at, newer.schedule_id) > (s.created_at, s.schedule_id)
              )""" if live_only else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.employee_published_schedule(p_employee_id integer)
        RETURNS TABLE (
            schedule_id uuid, week_start date, shift_id uuid, location_id integer, station_id text,
            start_at timestamptz, end_at timestamptz, role text, is_meal_break_covered boolean)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT s.schedule_id, s.week_start, sh.shift_id, sh.location_id, sh.station_id,
                   sh.start_at, sh.end_at, sh.role, a.is_meal_break_covered
            FROM public.shift_assignments a
            JOIN public.shifts sh ON (sh.tenant_id, sh.shift_id) = (a.tenant_id, a.shift_id)
            JOIN public.schedules s ON (s.tenant_id, s.schedule_id) = (sh.tenant_id, sh.schedule_id)
            WHERE a.tenant_id = public.app_current_tenant()
              AND a.employee_id = public.app_current_employee()
              AND a.employee_id = p_employee_id
              AND s.status = 'published'{live_publication}
        $$
    """)


def upgrade() -> None:
    _replace_schedule(live_only=True)
    # Resolve the same timezone as the manager view, even for an empty week,
    # without exposing the tenants table to the employee role.
    op.execute("""
        CREATE FUNCTION public.employee_schedule_timezone() RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT t.timezone
            FROM public.tenants t
            JOIN public.employees e ON e.tenant_id = t.id
            WHERE t.id = public.app_current_tenant()
              AND e.employee_id = public.app_current_employee()
              AND e.deleted_at IS NULL
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_schedule_timezone() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_schedule_timezone() TO app_employee")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.employee_schedule_timezone()")
    _replace_schedule(live_only=False)
