"""Capture append-only attendance punches and audited corrections.

Revision ID: 0034
Revises: 0033
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.time_entries (
            tenant_id uuid NOT NULL,
            employee_id integer NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            shift_id uuid,
            kind text NOT NULL CHECK (kind IN ('clock_in', 'clock_out', 'break_start', 'break_end')),
            punched_at timestamptz NOT NULL,
            source text NOT NULL DEFAULT 'employee' CHECK (source IN ('employee', 'manager', 'device')),
            corrected_from uuid,
            correction_note text,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, employee_id, id),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id),
            FOREIGN KEY (tenant_id, shift_id) REFERENCES public.shifts (tenant_id, shift_id),
            FOREIGN KEY (tenant_id, employee_id, corrected_from)
                REFERENCES public.time_entries (tenant_id, employee_id, id),
            CHECK (corrected_from IS NULL OR corrected_from <> id),
            CHECK (
                (corrected_from IS NULL AND correction_note IS NULL)
                OR (corrected_from IS NOT NULL AND source = 'manager' AND shift_id IS NOT NULL
                    AND correction_note IS NOT NULL AND char_length(btrim(correction_note)) BETWEEN 1 AND 1000)
            )
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX time_entries_raw_shift_punch
            ON public.time_entries (tenant_id, employee_id, shift_id, kind)
            WHERE corrected_from IS NULL AND shift_id IS NOT NULL
    """)
    op.execute("""
        CREATE UNIQUE INDEX time_entries_one_successor
            ON public.time_entries (tenant_id, employee_id, corrected_from)
            WHERE corrected_from IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX time_entries_punch_time
            ON public.time_entries (tenant_id, punched_at)
    """)
    op.execute("ALTER TABLE public.time_entries ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.time_entries FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.time_entries
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("""
        CREATE POLICY employee_self_scope ON public.time_entries AS RESTRICTIVE TO app_employee
        USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
        WITH CHECK (
            tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee()
            AND source = 'employee' AND corrected_from IS NULL AND correction_note IS NULL
            AND public.employee_schedule_timezone() IS NOT NULL
            AND (shift_id IS NULL OR shift_id IN (
                SELECT s.shift_id FROM public.employee_published_schedule(public.app_current_employee()) s
            ))
        )
    """)
    op.execute("GRANT SELECT ON public.time_entries TO app_ro")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.time_entries TO app_rw")
    op.execute("GRANT SELECT, INSERT ON public.time_entries TO app_employee")

    op.execute("""
        CREATE FUNCTION public.protect_time_entry() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            RAISE EXCEPTION 'time entries are append-only' USING ERRCODE = '42501';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER time_entries_append_only
        BEFORE UPDATE OR DELETE ON public.time_entries
        FOR EACH ROW EXECUTE FUNCTION public.protect_time_entry()
    """)
    op.execute("""
        CREATE FUNCTION public.employee_attendance_shift_locations()
        RETURNS TABLE (shift_id uuid, location_id integer)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
            SELECT DISTINCT s.shift_id, s.location_id
            FROM public.time_entries p
            JOIN public.shifts s USING (tenant_id, shift_id)
            WHERE p.tenant_id = public.app_current_tenant()
              AND p.employee_id = public.app_current_employee()
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.employee_attendance_shift_locations() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.employee_attendance_shift_locations() TO app_employee")

    # The correction and audit are one statement. app_rw can still insert raw device punches
    # but direct inserts cannot create unaudited correction rows.
    op.execute("""
        CREATE POLICY corrections_require_definer ON public.time_entries AS RESTRICTIVE
        FOR INSERT TO app_rw WITH CHECK (corrected_from IS NULL)
    """)
    op.execute("""
        CREATE FUNCTION public.record_time_entry_correction(
            p_shift uuid, p_employee integer, p_punch uuid, p_punched_at timestamptz,
            p_note text, p_actor uuid
        )
        RETURNS SETOF public.time_entries LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_previous public.time_entries;
            v_corrected public.time_entries;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users
                WHERE tenant_id = v_tenant AND id = p_actor AND is_active
                  AND role IN ('owner', 'manager')
            ) THEN
                RAISE EXCEPTION 'invalid correction actor' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_previous FROM public.time_entries
            WHERE tenant_id = v_tenant AND employee_id = p_employee AND shift_id = p_shift AND id = p_punch;
            IF NOT FOUND THEN
                RETURN;
            END IF;

            INSERT INTO public.time_entries
                (tenant_id, employee_id, shift_id, kind, punched_at, source, corrected_from, correction_note)
            VALUES (v_tenant, p_employee, p_shift, v_previous.kind, p_punched_at, 'manager', p_punch, p_note)
            ON CONFLICT (tenant_id, employee_id, corrected_from) WHERE corrected_from IS NOT NULL
            DO NOTHING RETURNING * INTO v_corrected;
            IF NOT FOUND THEN
                RETURN;
            END IF;

            INSERT INTO public.audit_log
                (tenant_id, actor_id, actor_type, action, target_type, target_id, before, after)
            VALUES (v_tenant, p_actor, 'tenant_user', 'time_entry.correct', 'time_entry', v_corrected.id,
                    jsonb_build_object('id', p_punch, 'punched_at', v_previous.punched_at),
                    jsonb_build_object('employee_id', p_employee, 'shift_id', p_shift, 'kind', v_previous.kind,
                                       'punched_at', p_punched_at, 'correction_note', p_note));
            RETURN NEXT v_corrected;
        END;
        $$
    """)
    signature = "public.record_time_entry_correction(uuid, integer, uuid, timestamptz, text, uuid)"
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_rw")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.record_time_entry_correction(uuid, integer, uuid, timestamptz, text, uuid)")
    op.execute("DROP FUNCTION public.employee_attendance_shift_locations()")
    op.execute("DROP TABLE public.time_entries")
    op.execute("DROP FUNCTION public.protect_time_entry()")
