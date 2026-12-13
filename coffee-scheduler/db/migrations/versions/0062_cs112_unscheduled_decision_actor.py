"""CS-112: retain the real review actor and atomically audit pending decisions."""

from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.unscheduled_punch_approvals
            ADD COLUMN decided_by uuid NULL DEFAULT NULL,
            ADD CONSTRAINT unscheduled_approvals_decided_by_fk
                FOREIGN KEY (tenant_id, decided_by) REFERENCES public.tenant_users (tenant_id, id)
                ON DELETE RESTRICT;

        REVOKE INSERT ON public.unscheduled_punch_approvals FROM app_employee;
        GRANT INSERT (tenant_id, id, employee_id, time_entry_id, manager_id)
            ON public.unscheduled_punch_approvals TO app_employee;
        REVOKE UPDATE ON public.unscheduled_punch_approvals FROM app_rw;

        CREATE FUNCTION public.decide_unscheduled_approval(p_id uuid, p_status text, p_actor uuid)
        RETURNS SETOF public.unscheduled_punch_approvals
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_row public.unscheduled_punch_approvals;
            v_before jsonb;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users
                WHERE tenant_id = v_tenant AND id = p_actor AND is_active
                  AND role IN ('owner', 'manager')
            ) THEN
                RAISE EXCEPTION 'invalid review actor' USING ERRCODE = '42501';
            END IF;
            IF p_status IS NULL OR p_status NOT IN ('approved', 'rejected') THEN
                RAISE EXCEPTION 'invalid review decision' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_row FROM public.unscheduled_punch_approvals
            WHERE tenant_id = v_tenant AND id = p_id FOR UPDATE;
            IF NOT FOUND THEN
                RETURN;
            END IF;
            IF v_row.status = 'pending' THEN
                v_before := to_jsonb(v_row);
                UPDATE public.unscheduled_punch_approvals
                SET status = p_status, decided_by = p_actor, decided_at = clock_timestamp()
                WHERE tenant_id = v_tenant AND id = p_id AND status = 'pending'
                RETURNING * INTO v_row;
                INSERT INTO public.audit_log
                    (tenant_id, actor_id, actor_type, action, target_type, target_id, before, after)
                VALUES (v_tenant, p_actor, 'tenant_user', 'unscheduled_approval.decide',
                        'unscheduled_punch_approval', v_row.id, v_before, to_jsonb(v_row));
            END IF;
            RETURN NEXT v_row;
        END $$;
        REVOKE ALL ON FUNCTION public.decide_unscheduled_approval(uuid, text, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.decide_unscheduled_approval(uuid, text, uuid) TO app_rw;
    """)


def downgrade() -> None:
    op.execute("""
        INSERT INTO public.audit_log
            (tenant_id, actor_id, actor_type, action, target_type, target_id, after)
        SELECT tenant_id, decided_by,
               CASE WHEN decided_by IS NULL THEN 'system' ELSE 'tenant_user' END,
               'unscheduled_approval.rollback_snapshot', 'unscheduled_punch_approval', id, to_jsonb(a)
        FROM public.unscheduled_punch_approvals a WHERE status <> 'pending';
        DROP FUNCTION public.decide_unscheduled_approval(uuid, text, uuid);
        ALTER TABLE public.unscheduled_punch_approvals DROP COLUMN decided_by;
        REVOKE INSERT (tenant_id, id, employee_id, time_entry_id, manager_id)
            ON public.unscheduled_punch_approvals FROM app_employee;
        GRANT INSERT ON public.unscheduled_punch_approvals TO app_employee;
        GRANT UPDATE ON public.unscheduled_punch_approvals TO app_rw;
    """)
