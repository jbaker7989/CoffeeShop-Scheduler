"""Add draft concurrency and scoped edit audit recording.

Revision ID: 0031
Revises: 0030
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 already grants app_rw INSERT, UPDATE and DELETE on both assignment tables.
    op.execute("ALTER TABLE public.schedules ADD COLUMN row_version integer NOT NULL DEFAULT 1")
    op.execute("""
        CREATE FUNCTION public.record_schedule_edit(
            p_schedule uuid, p_actor uuid, p_operation text, p_employee integer, p_old_shift uuid, p_new_shift uuid
        )
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_row_version integer;
        BEGIN
            SELECT row_version INTO STRICT v_row_version FROM public.schedules
            WHERE tenant_id = v_tenant AND schedule_id = p_schedule
              AND status = 'draft' AND deleted_at IS NULL;
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users
                WHERE tenant_id = v_tenant AND id = p_actor AND is_active
                  AND role IN ('owner', 'manager')
            ) THEN
                RAISE EXCEPTION 'invalid schedule editor' USING ERRCODE = '42501';
            END IF;
            IF p_operation IS NULL OR p_operation NOT IN ('add', 'move', 'remove') THEN
                RAISE EXCEPTION 'invalid schedule edit operation' USING ERRCODE = '22023';
            END IF;
            INSERT INTO public.audit_log
                (tenant_id, actor_id, actor_type, action, target_type, target_id, before, after, at)
            VALUES (v_tenant, p_actor, 'tenant_user', 'schedule.edit', 'schedule', p_schedule,
                    jsonb_build_object('row_version', v_row_version - 1, 'shift_id', p_old_shift),
                    jsonb_build_object('row_version', v_row_version, 'shift_id', p_new_shift,
                                       'employee_id', p_employee, 'operation', p_operation),
                    clock_timestamp());
        END;
        $$
    """)
    signature = "public.record_schedule_edit(uuid, uuid, text, integer, uuid, uuid)"
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_rw")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.record_schedule_edit(uuid, uuid, text, integer, uuid, uuid)")
    op.execute("ALTER TABLE public.schedules DROP COLUMN row_version")
