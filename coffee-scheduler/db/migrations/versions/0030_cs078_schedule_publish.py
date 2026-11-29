"""Add immutable schedule publications and employee notices.

Revision ID: 0030
Revises: 0029
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.schedules
            ADD COLUMN version integer NOT NULL DEFAULT 1,
            ADD COLUMN published_at timestamptz,
            ADD COLUMN published_by uuid,
            ADD CONSTRAINT schedules_published_by_fkey
                FOREIGN KEY (tenant_id, published_by) REFERENCES public.tenant_users (tenant_id, id)
    """)
    # Existing duplicates were already hidden by CS-072's newest-live selection.
    op.execute("""
        WITH ranked AS (
            SELECT tenant_id, schedule_id, deleted_at,
                   row_number() OVER (
                       PARTITION BY tenant_id, location_id, week_start
                       ORDER BY (deleted_at IS NULL) DESC, created_at DESC, schedule_id DESC
                   ) AS position
            FROM public.schedules
            WHERE status = 'published' AND location_id IS NOT NULL AND week_start IS NOT NULL
        )
        UPDATE public.schedules s SET status = 'superseded'
        FROM ranked r
        WHERE (s.tenant_id, s.schedule_id) = (r.tenant_id, r.schedule_id)
          AND (r.position > 1 OR r.deleted_at IS NOT NULL)
    """)
    op.execute("""
        CREATE UNIQUE INDEX schedules_one_publication
        ON public.schedules (tenant_id, location_id, week_start) WHERE status = 'published'
    """)
    op.execute("""
        CREATE TABLE public.schedule_versions (
            tenant_id uuid NOT NULL REFERENCES public.tenants (id) ON DELETE CASCADE,
            schedule_id uuid NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            published_at timestamptz NOT NULL,
            published_by uuid NOT NULL,
            snapshot jsonb NOT NULL,
            diff jsonb,
            PRIMARY KEY (tenant_id, schedule_id, version),
            FOREIGN KEY (tenant_id, schedule_id) REFERENCES public.schedules (tenant_id, schedule_id),
            FOREIGN KEY (tenant_id, published_by) REFERENCES public.tenant_users (tenant_id, id)
        )
    """)
    op.execute("""
        CREATE TABLE public.schedule_notifications (
            tenant_id uuid NOT NULL REFERENCES public.tenants (id) ON DELETE CASCADE,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            schedule_id uuid NOT NULL,
            version integer NOT NULL,
            employee_id integer NOT NULL,
            location_id integer NOT NULL,
            week_start date NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            read_at timestamptz,
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, schedule_id, version, employee_id),
            FOREIGN KEY (tenant_id, schedule_id, version)
                REFERENCES public.schedule_versions (tenant_id, schedule_id, version),
            FOREIGN KEY (tenant_id, employee_id) REFERENCES public.employees (tenant_id, employee_id)
        )
    """)
    for table in ("schedule_versions", "schedule_notifications"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON public.{table} TO app_ro, app_rw
            USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant())
        """)
        op.execute(f"GRANT SELECT ON public.{table} TO app_ro")
        op.execute(f"GRANT SELECT, INSERT ON public.{table} TO app_rw")
    op.execute("""
        CREATE POLICY employee_self_scope ON public.schedule_notifications TO app_employee
        USING (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
        WITH CHECK (tenant_id = public.app_current_tenant() AND employee_id = public.app_current_employee())
    """)
    op.execute("GRANT SELECT, UPDATE (read_at) ON public.schedule_notifications TO app_employee")
    op.execute("""
        CREATE INDEX schedule_notifications_inbox ON public.schedule_notifications
        (tenant_id, employee_id, created_at DESC, id)
    """)
    # 0014 removed app_rw's raw audit grants. Keep this operation-specific, in the caller's transaction.
    op.execute("""
        CREATE FUNCTION public.record_schedule_publish(p_schedule uuid, p_actor uuid, p_changed boolean)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_version integer;
        BEGIN
            SELECT version INTO STRICT v_version FROM public.schedules
            WHERE tenant_id = v_tenant AND schedule_id = p_schedule
              AND status = 'published' AND deleted_at IS NULL;
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users
                WHERE tenant_id = v_tenant AND id = p_actor AND is_active AND role IN ('owner', 'manager')
            ) THEN
                RAISE EXCEPTION 'invalid publication actor' USING ERRCODE = '42501';
            END IF;
            INSERT INTO public.audit_log (tenant_id, actor_id, actor_type, action, target_type, target_id, after, at)
            VALUES (v_tenant, p_actor, 'tenant_user', 'schedule.publish', 'schedule', p_schedule,
                    jsonb_build_object('version', v_version, 'changed', p_changed), clock_timestamp());
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.record_schedule_publish(uuid, uuid, boolean) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.record_schedule_publish(uuid, uuid, boolean) TO app_rw")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.record_schedule_publish(uuid, uuid, boolean)")
    op.execute("DROP TABLE public.schedule_notifications")
    op.execute("DROP TABLE public.schedule_versions")
    op.execute("DROP INDEX public.schedules_one_publication")
    op.execute("""
        ALTER TABLE public.schedules
            DROP CONSTRAINT schedules_published_by_fkey,
            DROP COLUMN published_by,
            DROP COLUMN published_at,
            DROP COLUMN version
    """)
