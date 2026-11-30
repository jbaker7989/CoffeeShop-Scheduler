"""Restrict employees to filing and cancelling their own pending time-off requests.

Revision ID: 0033
Revises: 0032
"""

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE UPDATE ON public.time_off_requests FROM app_employee")
    op.execute("""
        CREATE POLICY employee_insert_requested ON public.time_off_requests
        AS RESTRICTIVE FOR INSERT TO app_employee
        WITH CHECK (
            status = 'requested' AND decided_at IS NULL AND decided_by IS NULL AND decision_note IS NULL
        )
    """)
    # Scope both identities explicitly because the function owner may bypass RLS.
    op.execute("""
        CREATE FUNCTION public.employee_cancel_time_off(p_request_id uuid)
        RETURNS SETOF public.time_off_requests
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            UPDATE public.time_off_requests
            SET status = 'cancelled'
            WHERE tenant_id = public.app_current_tenant()
              AND employee_id = public.app_current_employee()
              AND id = p_request_id
              AND status = 'requested'
            RETURNING *
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_cancel_time_off(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_cancel_time_off(uuid) TO app_employee")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.employee_cancel_time_off(uuid)")
    op.execute("DROP POLICY employee_insert_requested ON public.time_off_requests")
    op.execute("GRANT UPDATE ON public.time_off_requests TO app_employee")
