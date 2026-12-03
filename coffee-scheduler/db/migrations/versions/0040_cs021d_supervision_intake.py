"""Scope reviewed supervision imports to a dedicated database role."""

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE ROLE supervision_ops NOLOGIN")
    op.execute("GRANT USAGE ON SCHEMA public TO supervision_ops")
    op.execute("GRANT EXECUTE ON FUNCTION public.lock_schedule_evidence(uuid) TO supervision_ops")
    op.execute("GRANT SELECT (id, timezone, status) ON public.tenants TO supervision_ops")
    op.execute("""
        ALTER TABLE public.store_supervision_operating_days
          ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
          ADD COLUMN source_digest text CHECK (source_digest ~ '^[0-9a-f]{64}$')
    """)
    for table in ("store_supervision_operating_days", "store_supervision_duty"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO supervision_ops")
    op.execute("""
        CREATE FUNCTION public.audit_reviewed_supervision_day() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF NEW.source_digest IS NULL THEN RETURN NULL; END IF;
            INSERT INTO public.audit_log (tenant_id, actor_type, action, target_type, before, after)
            VALUES (NEW.tenant_id, 'system', 'supervision.reviewed', 'store_supervision_operating_day',
                CASE WHEN TG_OP = 'UPDATE' THEN
                    jsonb_build_object('revision', OLD.revision, 'source_digest', OLD.source_digest)
                END,
                jsonb_build_object('location_id', NEW.location_id, 'local_day', NEW.local_day,
                    'revision', NEW.revision, 'source_digest', NEW.source_digest, 'operator', session_user));
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_reviewed_supervision_day() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER reviewed_supervision_day_audit AFTER INSERT OR UPDATE
        ON public.store_supervision_operating_days
        FOR EACH ROW EXECUTE FUNCTION public.audit_reviewed_supervision_day()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM public.store_supervision_operating_days WHERE source_digest IS NOT NULL)
            THEN RAISE EXCEPTION 'Cannot remove supervision revision metadata with reviewed evidence'; END IF;
        END $$
    """)
    op.execute("DROP TRIGGER reviewed_supervision_day_audit ON public.store_supervision_operating_days")
    op.execute("DROP FUNCTION public.audit_reviewed_supervision_day()")
    op.execute("ALTER TABLE public.store_supervision_operating_days DROP COLUMN source_digest, DROP COLUMN revision")
    for table in ("store_supervision_operating_days", "store_supervision_duty"):
        op.execute(f"REVOKE ALL ON public.{table} FROM supervision_ops")
    op.execute("REVOKE SELECT (id, timezone, status) ON public.tenants FROM supervision_ops")
    op.execute("REVOKE EXECUTE ON FUNCTION public.lock_schedule_evidence(uuid) FROM supervision_ops")
    op.execute("REVOKE USAGE ON SCHEMA public FROM supervision_ops")
    op.execute("DROP ROLE supervision_ops")
