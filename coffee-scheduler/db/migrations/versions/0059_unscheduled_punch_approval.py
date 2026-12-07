"""Unscheduled punch manager-approval workflow.

An employee who clocks in to an UNSCHEDULED shift must route the punch to a manager for approval.
This adds ``unscheduled_punch_approvals`` (one pending/approved/rejected record per unscheduled
clock-in time entry, bound to the chosen manager) and ``list_tenant_managers()`` so an employee can
be shown the tenant's managers without direct access to the credential table.
"""

from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.unscheduled_punch_approvals (
            tenant_id uuid NOT NULL REFERENCES public.tenants (id) ON DELETE CASCADE,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            employee_id integer NOT NULL,
            time_entry_id uuid NOT NULL,
            manager_id uuid NOT NULL,
            status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            decided_at timestamptz,
            CHECK ((status = 'pending') = (decided_at IS NULL)),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, time_entry_id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            FOREIGN KEY (tenant_id, manager_id) REFERENCES public.tenant_users (tenant_id, id)
        );
        ALTER TABLE public.unscheduled_punch_approvals ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.unscheduled_punch_approvals FORCE ROW LEVEL SECURITY;

        -- An employee sees and creates only their own approval requests.
        CREATE POLICY employee_own ON public.unscheduled_punch_approvals TO app_employee
            USING (tenant_id = public.app_current_tenant()
                   AND employee_id = NULLIF(current_setting('app.employee_id', true), '')::integer)
            WITH CHECK (tenant_id = public.app_current_tenant()
                   AND employee_id = NULLIF(current_setting('app.employee_id', true), '')::integer);
        -- Managers read (app_ro) and decide (app_rw) every request in their tenant.
        CREATE POLICY tenant_read ON public.unscheduled_punch_approvals AS PERMISSIVE FOR SELECT
            TO app_ro, app_rw USING (tenant_id = public.app_current_tenant());
        CREATE POLICY tenant_decide ON public.unscheduled_punch_approvals AS PERMISSIVE FOR UPDATE
            TO app_rw USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant());

        GRANT SELECT, INSERT ON public.unscheduled_punch_approvals TO app_employee;
        GRANT SELECT ON public.unscheduled_punch_approvals TO app_ro;
        GRANT SELECT, UPDATE ON public.unscheduled_punch_approvals TO app_rw;

        -- The tenant's active managers, for the employee-facing approver picker. SECURITY DEFINER so an
        -- employee role can read the manager roster without direct SELECT on the credential table;
        -- scoped to the caller's tenant and exposing only id/email/role (never the password hash).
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


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION IF EXISTS public.list_tenant_managers();
        DROP TABLE IF EXISTS public.unscheduled_punch_approvals;
    """)
