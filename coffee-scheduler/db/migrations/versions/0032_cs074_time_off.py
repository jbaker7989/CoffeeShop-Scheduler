"""Time-off / PTO requests with a self-scoped request→decision state machine.

Revision ID: 0032
Revises: 0031
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.time_off_requests (
            tenant_id uuid NOT NULL,
            employee_id integer NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            start_date date NOT NULL,
            end_date date NOT NULL,
            reason text,
            status text NOT NULL DEFAULT 'requested'
                CHECK (status IN ('requested', 'approved', 'denied', 'cancelled')),
            requested_at timestamptz NOT NULL DEFAULT now(),
            decided_at timestamptz,
            decided_by uuid,
            decision_note text,
            PRIMARY KEY (tenant_id, employee_id, id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            CHECK (start_date <= end_date),
            -- A decided request (approved/denied) records who/when; a decision cannot be blank.
            CHECK (status NOT IN ('approved', 'denied') OR (decided_at IS NOT NULL AND decided_by IS NOT NULL)),
            -- A requested/approved request must not overlap another live one for the same
            -- employee; denied/cancelled are terminal and excluded from the no-overlap rule.
            CONSTRAINT time_off_no_overlap EXCLUDE USING gist (
                tenant_id WITH =, employee_id WITH =,
                daterange(start_date, end_date, '[]') WITH &&
            ) WHERE (status IN ('requested', 'approved'))
        )
    """)
    op.execute("ALTER TABLE public.time_off_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.time_off_requests FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.time_off_requests
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    # An employee reads, files and cancels only their own requests; the decision transition
    # (approved/denied) is a manager action under app_rw, never the employee role.
    op.execute("""
        CREATE POLICY employee_self_scope ON public.time_off_requests
        AS RESTRICTIVE TO app_employee
        USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
        WITH CHECK (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
    """)
    op.execute("GRANT SELECT ON public.time_off_requests TO app_ro")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.time_off_requests TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.time_off_requests TO app_employee")

    # app_rw cannot INSERT audit_log directly (migration 0014); a scoped definer records a
    # time-off decision in the tenant's audit trail, mirroring the schedule-publish path.
    op.execute("""
        CREATE FUNCTION public.record_time_off_decision(p_request_id uuid, p_actor uuid, p_action text)
        RETURNS bigint LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            INSERT INTO public.audit_log (tenant_id, actor_id, actor_type, action, target_type, target_id, at)
            VALUES (public.app_current_tenant(), p_actor, 'tenant_user', p_action, 'time_off_request', p_request_id, now())
            RETURNING id
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.record_time_off_decision(uuid, uuid, text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.record_time_off_decision(uuid, uuid, text) TO app_rw")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.record_time_off_decision(uuid, uuid, text)")
    op.execute("DROP TABLE public.time_off_requests")
