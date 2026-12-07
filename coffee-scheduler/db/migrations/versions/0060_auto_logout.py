"""8-hour auto-logout: system-sourced punches + manager alerts.

An employee who clocks in and never clocks out is automatically clocked out at 8 hours, with a
jurisdiction meal break inserted, and a manager is alerted. Auto-generated punches carry
``source = 'system'`` so every report can show them as "Auto Logout". ``auto_logout_alerts`` is the
manager-facing in-app notification for each auto-logout.
"""

from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.time_entries DROP CONSTRAINT time_entries_source_check;
        ALTER TABLE public.time_entries
            ADD CONSTRAINT time_entries_source_check
            CHECK (source IN ('employee', 'manager', 'device', 'system'));

        CREATE TABLE public.auto_logout_alerts (
            tenant_id uuid NOT NULL REFERENCES public.tenants (id) ON DELETE CASCADE,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            employee_id integer NOT NULL,
            clock_in_id uuid NOT NULL,
            clock_out_id uuid NOT NULL,
            auto_logout_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            read_at timestamptz,
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, clock_out_id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id)
        );
        ALTER TABLE public.auto_logout_alerts ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.auto_logout_alerts FORCE ROW LEVEL SECURITY;
        -- Managers read (app_ro) and dismiss (app_rw); the sweep writes as app_rw.
        CREATE POLICY tenant_read ON public.auto_logout_alerts AS PERMISSIVE FOR SELECT
            TO app_ro, app_rw USING (tenant_id = public.app_current_tenant());
        CREATE POLICY tenant_write ON public.auto_logout_alerts AS PERMISSIVE
            FOR ALL TO app_rw USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant());
        GRANT SELECT ON public.auto_logout_alerts TO app_ro;
        GRANT SELECT, INSERT, UPDATE ON public.auto_logout_alerts TO app_rw;
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE IF EXISTS public.auto_logout_alerts;
        ALTER TABLE public.time_entries DROP CONSTRAINT time_entries_source_check;
        ALTER TABLE public.time_entries
            ADD CONSTRAINT time_entries_source_check
            CHECK (source IN ('employee', 'manager', 'device'));
    """)
