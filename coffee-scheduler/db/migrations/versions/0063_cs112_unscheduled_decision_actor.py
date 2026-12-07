"""CS-112: record who decided an unscheduled clock-in, through an audited transition.

Adds nullable ``decided_by`` to ``unscheduled_punch_approvals``. Pre-existing decisions keep
``NULL`` because the actual actor cannot be reconstructed from the designated manager.
``decide_unscheduled_punch_approval`` becomes the only manager write path: it updates a pending
row, records status, time and actor together, and appends an ``audit_log`` row in the same
transaction. ``app_rw`` loses direct ``UPDATE``. Employees may insert only the request fields.

Revision 0062 is reserved for separate in-flight availability work, so this revision follows
0061; rebase ``down_revision`` if 0062 lands first.

Revision ID: 0063
Revises: 0061
"""

from alembic import op

revision = "0063"
down_revision = "0061"
branch_labels = None
depends_on = None

_SIGNATURE = "public.decide_unscheduled_punch_approval(uuid, text, uuid)"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.unscheduled_punch_approvals ADD COLUMN decided_by uuid;
        ALTER TABLE public.unscheduled_punch_approvals
            ADD CONSTRAINT unscheduled_punch_approvals_decided_by_fkey
            FOREIGN KEY (tenant_id, decided_by) REFERENCES public.tenant_users (tenant_id, id)
            ON DELETE NO ACTION ON UPDATE NO ACTION;
        ALTER TABLE public.unscheduled_punch_approvals
            ADD CONSTRAINT unscheduled_punch_approvals_actor_decided
            CHECK (decided_by IS NULL OR status <> 'pending');

        REVOKE UPDATE ON public.unscheduled_punch_approvals FROM app_rw;
        REVOKE INSERT ON public.unscheduled_punch_approvals FROM app_employee;
        GRANT INSERT (tenant_id, employee_id, time_entry_id, manager_id)
            ON public.unscheduled_punch_approvals TO app_employee;
    """)
    op.execute(f"""
        CREATE FUNCTION {_SIGNATURE.replace('(uuid, text, uuid)', '(p_approval uuid, p_status text, p_actor uuid)')}
        RETURNS TABLE (id uuid, status text, decided_at timestamptz, decided_by uuid, outcome text)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            v_tenant uuid := public.app_current_tenant();
            v_row public.unscheduled_punch_approvals;
        BEGIN
            IF p_status NOT IN ('approved', 'rejected') THEN
                RAISE EXCEPTION 'invalid decision' USING ERRCODE = '22023';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_users u
                WHERE u.tenant_id = v_tenant AND u.id = p_actor AND u.is_active AND u.role IN ('owner', 'manager')
            ) THEN
                RAISE EXCEPTION 'invalid decision actor' USING ERRCODE = '42501';
            END IF;
            -- The row lock serializes concurrent decisions; the loser re-reads the recorded one.
            SELECT * INTO v_row FROM public.unscheduled_punch_approvals a
            WHERE a.tenant_id = v_tenant AND a.id = p_approval FOR UPDATE;
            IF NOT FOUND THEN
                RETURN;
            END IF;
            IF v_row.status <> 'pending' THEN
                RETURN QUERY SELECT v_row.id, v_row.status, v_row.decided_at, v_row.decided_by,
                    CASE WHEN v_row.status = p_status THEN 'replayed' ELSE 'conflict' END;
                RETURN;
            END IF;
            UPDATE public.unscheduled_punch_approvals a
            SET status = p_status, decided_at = clock_timestamp(), decided_by = p_actor
            WHERE a.tenant_id = v_tenant AND a.id = p_approval
            RETURNING * INTO v_row;
            INSERT INTO public.audit_log
                (tenant_id, actor_id, actor_type, action, target_type, target_id, before, after)
            VALUES (v_tenant, p_actor, 'tenant_user', 'unscheduled_punch.decide', 'unscheduled_punch_approval',
                    v_row.id,
                    jsonb_build_object('status', 'pending', 'manager_id', v_row.manager_id),
                    jsonb_build_object('status', v_row.status, 'decided_at', v_row.decided_at,
                                       'decided_by', v_row.decided_by, 'employee_id', v_row.employee_id,
                                       'time_entry_id', v_row.time_entry_id));
            RETURN QUERY SELECT v_row.id, v_row.status, v_row.decided_at, v_row.decided_by, 'decided'::text;
        END;
        $$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO app_rw")


def downgrade() -> None:
    # decided_at and the append-only audit rows (which name the actor) survive the downgrade.
    op.execute(f"""
        DROP FUNCTION {_SIGNATURE};
        REVOKE INSERT (tenant_id, employee_id, time_entry_id, manager_id)
            ON public.unscheduled_punch_approvals FROM app_employee;
        GRANT INSERT ON public.unscheduled_punch_approvals TO app_employee;
        GRANT UPDATE ON public.unscheduled_punch_approvals TO app_rw;
        ALTER TABLE public.unscheduled_punch_approvals DROP CONSTRAINT unscheduled_punch_approvals_actor_decided;
        ALTER TABLE public.unscheduled_punch_approvals DROP CONSTRAINT unscheduled_punch_approvals_decided_by_fkey;
        ALTER TABLE public.unscheduled_punch_approvals DROP COLUMN decided_by;
    """)
