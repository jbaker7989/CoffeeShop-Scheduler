"""Store approved opt-ins to the CS-021f meal-period policy."""

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.store_meal_period_policies (
            tenant_id uuid NOT NULL,
            location_id integer NOT NULL,
            effective_from date NOT NULL CHECK (isfinite(effective_from)),
            source_ref text NOT NULL CHECK (length(btrim(source_ref)) BETWEEN 1 AND 120),
            PRIMARY KEY (tenant_id, location_id),
            FOREIGN KEY (tenant_id, location_id) REFERENCES public.stores (tenant_id, location_id)
        );
        ALTER TABLE public.store_meal_period_policies ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.store_meal_period_policies FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON public.store_meal_period_policies
            USING (tenant_id = public.app_current_tenant())
            WITH CHECK (tenant_id = public.app_current_tenant());
        GRANT SELECT ON public.store_meal_period_policies TO app_ro, app_rw;

        CREATE TRIGGER meal_policy_evidence_write
        BEFORE INSERT OR UPDATE OR DELETE ON public.store_meal_period_policies
        FOR EACH ROW EXECUTE FUNCTION public.lock_schedule_evidence_write();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.store_meal_period_policies) THEN
                RAISE EXCEPTION 'Cannot remove retained store meal policy evidence';
            END IF;
        END $$;
        DROP TABLE public.store_meal_period_policies;
    """)
