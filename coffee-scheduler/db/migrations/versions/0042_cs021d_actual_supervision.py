"""Retain immutable, tenant-scoped reviews of actual supervision."""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.store_actual_supervision_reviews (
            tenant_id uuid NOT NULL,
            location_id integer NOT NULL,
            local_day date NOT NULL,
            revision integer NOT NULL CHECK (revision > 0),
            operating tstzmultirange NOT NULL,
            observed jsonb NOT NULL CHECK (
                jsonb_typeof(observed) = 'array' AND jsonb_array_length(observed) <= 100
            ),
            source_ref text NOT NULL CHECK (source_ref ~ '^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$'),
            source_digest text NOT NULL CHECK (source_digest ~ '^[0-9a-f]{64}$'),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, location_id, local_day, revision),
            FOREIGN KEY (tenant_id, location_id) REFERENCES public.stores (tenant_id, location_id) ON DELETE RESTRICT
        )
    """)
    op.execute("ALTER TABLE public.store_actual_supervision_reviews ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.store_actual_supervision_reviews FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_isolation ON public.store_actual_supervision_reviews
        USING (tenant_id = public.app_current_tenant())
        WITH CHECK (tenant_id = public.app_current_tenant())
    """)
    op.execute("GRANT SELECT ON public.store_actual_supervision_reviews TO app_ro, supervision_ops")
    op.execute("""
        GRANT INSERT (tenant_id, location_id, local_day, revision, operating, observed, source_ref, source_digest)
        ON public.store_actual_supervision_reviews TO supervision_ops
    """)
    op.execute("GRANT SELECT (tenant_id, employee_id, id) ON public.employee_credentials TO supervision_ops")
    op.execute("""
        CREATE FUNCTION public.audit_actual_supervision_review() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO public.audit_log (tenant_id, actor_type, action, target_type, after, at)
            VALUES (NEW.tenant_id, 'system', 'supervision.actual_reviewed', 'store_actual_supervision_review',
                jsonb_build_object('location_id', NEW.location_id, 'local_day', NEW.local_day,
                    'revision', NEW.revision, 'source_digest', NEW.source_digest, 'operator', session_user),
                NEW.recorded_at);
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_actual_supervision_review() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER actual_supervision_review_audit AFTER INSERT ON public.store_actual_supervision_reviews
        FOR EACH ROW EXECUTE FUNCTION public.audit_actual_supervision_review()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.store_actual_supervision_reviews)
            THEN RAISE EXCEPTION 'Cannot remove actual supervision review history'; END IF;
        END $$
    """)
    op.execute("DROP TABLE public.store_actual_supervision_reviews")
    op.execute("DROP FUNCTION public.audit_actual_supervision_review()")
    op.execute("REVOKE SELECT (tenant_id, employee_id, id) ON public.employee_credentials FROM supervision_ops")
