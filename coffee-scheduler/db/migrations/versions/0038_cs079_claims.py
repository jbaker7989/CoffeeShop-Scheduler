"""Persist an opening's pending reservations and confirmed award history."""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


# These writes can change the facts used by an open-shift award.
EVIDENCE_TABLES = (
    "employees", "employee_credentials", "employee_availability", "time_off_requests", "labor_rules",
    "coverage_rules", "employer_config", "stores", "store_hours", "stations", "shift_rules",
    "schedules", "shifts", "shift_assignments", "forecasts", "throughput_standards",
    "consent_waivers", "school_calendar_days", "holidays",
)


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.lock_schedule_evidence(scope uuid) RETURNS void
        LANGUAGE sql VOLATILE SET search_path = pg_catalog AS $$
            SELECT pg_advisory_xact_lock(hashtextextended('schedule-evidence:' || scope::text, 0))
            WHERE scope = public.app_current_tenant()
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.lock_schedule_evidence(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.lock_schedule_evidence(uuid) TO app_rw")
    op.execute("""
        CREATE FUNCTION public.lock_schedule_evidence_write() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                PERFORM pg_advisory_xact_lock(hashtextextended('schedule-evidence:' || OLD.tenant_id::text, 0));
            END IF;
            IF TG_OP <> 'DELETE' THEN
                IF TG_OP = 'INSERT' OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
                    PERFORM pg_advisory_xact_lock(hashtextextended('schedule-evidence:' || NEW.tenant_id::text, 0));
                END IF;
                RETURN NEW;
            END IF;
            RETURN OLD;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.lock_schedule_evidence_write() FROM PUBLIC")
    for table in EVIDENCE_TABLES:
        op.execute(f"""
            CREATE TRIGGER open_shift_evidence_write BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write()
        """)
    op.execute("""
        CREATE TABLE public.open_shift_claims (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            posting_id uuid NOT NULL,
            claimant uuid NOT NULL,
            employee_id integer NOT NULL,
            request_id uuid NOT NULL,
            quote text,
            submitted_quote text,
            status text NOT NULL CHECK (status IN ('pending', 'confirmed', 'rejected', 'withdrawn', 'expired')),
            expires_at timestamptz NOT NULL,
            decided_by uuid,
            schedule_id uuid,
            confirmed_version integer,
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, claimant, request_id),
            FOREIGN KEY (tenant_id, posting_id) REFERENCES public.open_shift_postings (tenant_id, id),
            FOREIGN KEY (tenant_id, claimant) REFERENCES public.tenant_users (tenant_id, id),
            FOREIGN KEY (tenant_id, decided_by) REFERENCES public.tenant_users (tenant_id, id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            FOREIGN KEY (tenant_id, schedule_id, confirmed_version)
                REFERENCES public.schedule_versions (tenant_id, schedule_id, version),
            CHECK ((status = 'confirmed') = (schedule_id IS NOT NULL AND confirmed_version IS NOT NULL)),
            CHECK ((schedule_id IS NULL) = (confirmed_version IS NULL)),
            CHECK ((status IN ('confirmed', 'rejected', 'withdrawn')) = (decided_by IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX open_shift_one_active_claim
        ON public.open_shift_claims (tenant_id, posting_id)
        WHERE status IN ('pending', 'confirmed')
    """)
    op.execute("ALTER TABLE public.open_shift_claims ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.open_shift_claims FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.open_shift_claims TO app_rw
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.open_shift_claims TO app_rw")
    op.execute("""
        CREATE FUNCTION public.open_shift_actor_matches(actor uuid, employee integer)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            PERFORM 1 FROM public.tenants t
                WHERE t.id = public.app_current_tenant() AND t.status = 'active' FOR SHARE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM 1 FROM public.tenant_users u
            WHERE u.tenant_id = public.app_current_tenant() AND u.id = actor AND u.is_active
              AND ((employee IS NULL AND u.role IN ('manager', 'owner'))
                   OR (employee IS NOT NULL AND u.role = 'staff' AND u.employee_id = employee))
            FOR SHARE;
            RETURN FOUND;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.open_shift_actor_matches(uuid, integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.open_shift_actor_matches(uuid, integer) TO app_rw")
    op.execute("""
        CREATE FUNCTION public.employee_reserved_openings() RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT posting_id FROM public.open_shift_claims
            WHERE tenant_id = public.app_current_tenant() AND status = 'pending'
              AND expires_at > statement_timestamp() AND public.app_current_employee() IS NOT NULL
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_reserved_openings() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_reserved_openings() TO app_employee")
    op.execute("""
        CREATE FUNCTION public.audit_open_shift_claim() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE actor uuid;
        BEGIN
            IF TG_OP = 'UPDATE' AND OLD.status = NEW.status THEN RETURN NULL; END IF;
            actor := CASE WHEN NEW.status = 'expired' THEN NULL ELSE COALESCE(NEW.decided_by, NEW.claimant) END;
            INSERT INTO public.audit_log
                (tenant_id, actor_id, actor_type, action, target_type, target_id, after, at)
            VALUES (NEW.tenant_id, actor, CASE WHEN actor IS NULL THEN 'system' ELSE 'tenant_user' END,
                    'open_shift.' || NEW.status, 'open_shift_claim', NEW.id,
                    jsonb_build_object('posting_id', NEW.posting_id, 'version', NEW.confirmed_version),
                    clock_timestamp());
            RETURN NULL;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_open_shift_claim() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER open_shift_claim_audit AFTER INSERT OR UPDATE ON public.open_shift_claims
        FOR EACH ROW EXECUTE FUNCTION public.audit_open_shift_claim()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.open_shift_claims)
            THEN RAISE EXCEPTION 'Cannot remove open-shift claim history'; END IF;
        END $$
    """)
    for table in EVIDENCE_TABLES:
        op.execute(f"DROP TRIGGER open_shift_evidence_write ON public.{table}")
    op.execute("DROP FUNCTION public.lock_schedule_evidence_write()")
    op.execute("DROP FUNCTION public.lock_schedule_evidence(uuid)")
    op.execute("DROP FUNCTION public.employee_reserved_openings()")
    op.execute("DROP TABLE public.open_shift_claims")
    op.execute("DROP FUNCTION public.audit_open_shift_claim()")
    op.execute("DROP FUNCTION public.open_shift_actor_matches(uuid, integer)")
