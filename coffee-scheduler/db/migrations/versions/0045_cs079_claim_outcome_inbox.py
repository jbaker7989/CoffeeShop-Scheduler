"""Publish one private inbox item per non-awarded terminal claim."""

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.open_shift_outcome_notifications (
            tenant_id uuid NOT NULL,
            claim_id uuid NOT NULL,
            outcome text NOT NULL CHECK (outcome IN ('rejected','withdrawn','expired')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            read_at timestamptz,
            PRIMARY KEY (tenant_id, claim_id),
            FOREIGN KEY (tenant_id, claim_id)
                REFERENCES public.open_shift_claims (tenant_id, id) ON DELETE RESTRICT
        )
    """)
    op.execute("ALTER TABLE public.open_shift_outcome_notifications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.open_shift_outcome_notifications FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.open_shift_outcome_notifications TO app_rw
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("GRANT SELECT, UPDATE (read_at) ON public.open_shift_outcome_notifications TO app_rw")
    op.execute("""
        CREATE FUNCTION public.notify_open_shift_outcome() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO public.open_shift_outcome_notifications (tenant_id,claim_id,outcome)
            VALUES (NEW.tenant_id,NEW.id,NEW.status)
            ON CONFLICT (tenant_id, claim_id) DO NOTHING;
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.notify_open_shift_outcome() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER notify_open_shift_terminal_outcome AFTER UPDATE OF status ON public.open_shift_claims
        FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status IN ('rejected','withdrawn','expired'))
        EXECUTE FUNCTION public.notify_open_shift_outcome()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.open_shift_outcome_notifications)
            THEN RAISE EXCEPTION 'Cannot remove open-shift notification history'; END IF;
        END $$
    """)
    op.execute("DROP TRIGGER notify_open_shift_terminal_outcome ON public.open_shift_claims")
    op.execute("DROP FUNCTION public.notify_open_shift_outcome()")
    op.execute("DROP TABLE public.open_shift_outcome_notifications")
