"""Store per-assignment cover requests and audit no-show transitions.

Revision ID: 0035
Revises: 0034
"""

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.shift_cover_requests (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            shift_id uuid NOT NULL,
            employee_id integer NOT NULL,
            reason text NOT NULL DEFAULT 'no_show',
            status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'cancelled')),
            detected_at timestamptz NOT NULL,
            resolved_at timestamptz,
            resolution text,
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, shift_id) REFERENCES public.shifts (tenant_id, shift_id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX shift_cover_requests_active_assignment
        ON public.shift_cover_requests (tenant_id, shift_id, employee_id)
        WHERE status <> 'cancelled'
    """)
    op.execute("ALTER TABLE public.shift_cover_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.shift_cover_requests FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.shift_cover_requests
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("GRANT SELECT ON public.shift_cover_requests TO app_ro")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.shift_cover_requests TO app_rw")
    op.execute("""
        CREATE FUNCTION public.audit_shift_cover_request() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_action text;
            v_at timestamptz;
            v_before jsonb;
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM public.app_current_tenant() THEN
                RAISE EXCEPTION 'invalid cover request audit scope' USING ERRCODE = '42501';
            END IF;
            IF NEW.reason <> 'no_show' THEN
                RETURN NULL;
            END IF;

            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'open' THEN
                    RETURN NULL;
                END IF;
                v_action := 'no_show.detected';
                v_at := NEW.detected_at;
            ELSIF OLD.status = 'open' AND NEW.status = 'resolved' AND NEW.resolution = 'late_clock_in' THEN
                v_action := 'no_show.resolved';
                v_at := NEW.resolved_at;
                v_before := jsonb_build_object('status', OLD.status);
            ELSE
                RETURN NULL;
            END IF;

            INSERT INTO public.audit_log (tenant_id, actor_type, action, target_type, target_id, before, after, at)
            VALUES (NEW.tenant_id, 'system', v_action, 'shift_cover_request', NEW.id, v_before,
                    jsonb_build_object('shift_id', NEW.shift_id, 'employee_id', NEW.employee_id,
                                       'status', NEW.status, 'resolution', NEW.resolution), v_at);
            RETURN NULL;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_shift_cover_request() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER shift_cover_requests_audit
        AFTER INSERT OR UPDATE ON public.shift_cover_requests
        FOR EACH ROW EXECUTE FUNCTION public.audit_shift_cover_request()
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.shift_cover_requests")
    op.execute("DROP FUNCTION public.audit_shift_cover_request()")
