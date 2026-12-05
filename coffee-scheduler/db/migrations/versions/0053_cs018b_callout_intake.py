"""Persist and audit employee call-outs without recording a leave classification."""

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.shift_cover_requests
            ADD COLUMN reported_by uuid,
            ADD COLUMN schedule_version integer,
            ADD CONSTRAINT shift_cover_callout_identity CHECK (
                reason <> 'call_out' OR (
                    reported_by IS NOT NULL AND schedule_version IS NOT NULL AND schedule_version > 0
                )
            )
    """)
    op.execute("""
        CREATE FUNCTION public.audit_employee_callout() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM public.app_current_tenant()
               OR NOT public.open_shift_actor_matches(NEW.reported_by, NEW.employee_id) THEN
                RAISE EXCEPTION 'invalid call-out scope' USING ERRCODE = '42501';
            END IF;
            INSERT INTO public.audit_log
                (tenant_id, actor_id, actor_type, action, target_type, target_id, after, at)
            VALUES (NEW.tenant_id, NEW.reported_by, 'tenant_user', 'call_out.reported',
                    'shift_cover_request', NEW.id,
                    jsonb_build_object('shift_id', NEW.shift_id, 'coverage_owner', 'manager'), NEW.detected_at);
            RETURN NULL;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_employee_callout() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER employee_callout_audit AFTER INSERT ON public.shift_cover_requests
        FOR EACH ROW WHEN (NEW.reason = 'call_out') EXECUTE FUNCTION public.audit_employee_callout()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.shift_cover_requests WHERE reason = 'call_out') THEN
                RAISE EXCEPTION 'Cannot remove employee call-out history';
            END IF;
        END $$
    """)
    op.execute("DROP TRIGGER employee_callout_audit ON public.shift_cover_requests")
    op.execute("DROP FUNCTION public.audit_employee_callout()")
    op.execute("""
        ALTER TABLE public.shift_cover_requests
            DROP CONSTRAINT shift_cover_callout_identity,
            DROP COLUMN schedule_version,
            DROP COLUMN reported_by
    """)
