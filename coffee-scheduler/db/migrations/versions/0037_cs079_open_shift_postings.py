"""Store staff-visible postings for unassigned shifts in published schedules.

Revision ID: 0037
Revises: 0036
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.open_shift_postings (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            shift_id uuid NOT NULL,
            schedule_id uuid NOT NULL,
            schedule_version integer NOT NULL CHECK (schedule_version > 0),
            mode text NOT NULL CHECK (mode IN ('first_come', 'approval')),
            posted_by uuid NOT NULL,
            posted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, shift_id, schedule_id, schedule_version),
            FOREIGN KEY (tenant_id, shift_id) REFERENCES public.shifts (tenant_id, shift_id),
            FOREIGN KEY (tenant_id, schedule_id) REFERENCES public.schedules (tenant_id, schedule_id),
            FOREIGN KEY (tenant_id, posted_by) REFERENCES public.tenant_users (tenant_id, id)
        )
    """)
    op.execute("ALTER TABLE public.open_shift_postings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.open_shift_postings FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.open_shift_postings
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("GRANT SELECT ON public.open_shift_postings TO app_ro")
    op.execute("GRANT SELECT, INSERT ON public.open_shift_postings TO app_rw")
    op.execute("""
        CREATE FUNCTION public.validate_open_shift_post() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM public.app_current_tenant() THEN
                RAISE EXCEPTION 'invalid posting scope' USING ERRCODE = '42501';
            END IF;
            PERFORM 1 FROM public.tenants t WHERE t.id = NEW.tenant_id AND t.status = 'active' FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'inactive posting tenant' USING ERRCODE = '42501';
            END IF;
            PERFORM 1 FROM public.tenant_users u
            WHERE u.tenant_id = NEW.tenant_id AND u.id = NEW.posted_by
              AND u.is_active AND u.role IN ('owner', 'manager')
            FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'invalid posting actor' USING ERRCODE = '42501';
            END IF;

            RETURN NEW;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.validate_open_shift_post() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER open_shift_posting_validate BEFORE INSERT ON public.open_shift_postings
        FOR EACH ROW EXECUTE FUNCTION public.validate_open_shift_post()
    """)
    op.execute("""
        CREATE FUNCTION public.audit_open_shift_post() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO public.audit_log (tenant_id, actor_id, actor_type, action, target_type, target_id, after, at)
            VALUES (NEW.tenant_id, NEW.posted_by, 'tenant_user', 'open_shift.posted', 'open_shift', NEW.id,
                    jsonb_build_object('shift_id', NEW.shift_id, 'schedule_version', NEW.schedule_version,
                                       'mode', NEW.mode), NEW.posted_at);
            RETURN NULL;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_open_shift_post() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER open_shift_posting_audit AFTER INSERT ON public.open_shift_postings
        FOR EACH ROW EXECUTE FUNCTION public.audit_open_shift_post()
    """)
    op.execute("""
        CREATE FUNCTION public.employee_open_shifts()
        RETURNS TABLE (id uuid, shift_id uuid, schedule_version integer, mode text,
                       location_id integer, station_id text, role text, start_at timestamptz, end_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT p.id, p.shift_id, p.schedule_version, p.mode,
                   sh.location_id, sh.station_id, sh.role, sh.start_at, sh.end_at
            FROM public.open_shift_postings p
            JOIN public.shifts sh ON (sh.tenant_id, sh.shift_id, sh.schedule_id)
                = (p.tenant_id, p.shift_id, p.schedule_id)
            JOIN public.schedules s ON (s.tenant_id, s.schedule_id, s.version, s.location_id)
                = (sh.tenant_id, sh.schedule_id, p.schedule_version, sh.location_id)
            JOIN public.stores st ON (st.tenant_id, st.location_id) = (s.tenant_id, s.location_id)
            JOIN public.tenants t ON t.id = s.tenant_id
            WHERE p.tenant_id = public.app_current_tenant() AND t.status = 'active' AND st.deleted_at IS NULL
              AND EXISTS (
                  SELECT 1 FROM public.employees e
                  WHERE e.tenant_id = p.tenant_id AND e.employee_id = public.app_current_employee()
                    AND e.deleted_at IS NULL
              )
              AND s.status = 'published' AND s.deleted_at IS NULL AND sh.deleted_at IS NULL
              AND sh.start_at > statement_timestamp() AND sh.end_at > sh.start_at AND sh.role IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM public.shift_assignments a
                  WHERE a.tenant_id = p.tenant_id AND a.shift_id = sh.shift_id AND a.deleted_at IS NULL
              )
            ORDER BY sh.start_at, p.id
            LIMIT 100
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_open_shifts() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_open_shifts() TO app_employee")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.employee_open_shifts()")
    op.execute("DROP TABLE public.open_shift_postings")
    op.execute("DROP FUNCTION public.audit_open_shift_post()")
    op.execute("DROP FUNCTION public.validate_open_shift_post()")
