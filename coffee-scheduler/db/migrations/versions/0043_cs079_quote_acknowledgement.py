"""Audit an employee's acknowledgement of a changed pending claim price."""

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.audit_open_shift_quote_change() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            INSERT INTO public.audit_log (tenant_id, actor_id, actor_type, action, target_type, target_id, before, after)
            VALUES (NEW.tenant_id, NEW.claimant, 'tenant_user', 'open_shift.quote_acknowledged', 'open_shift_claim',
                NEW.id, jsonb_build_object('price_fingerprint', OLD.quote),
                jsonb_build_object('posting_id', NEW.posting_id, 'price_fingerprint', NEW.quote));
            RETURN NULL;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.audit_open_shift_quote_change() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER open_shift_quote_audit AFTER UPDATE OF quote ON public.open_shift_claims
        FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status = 'pending' AND OLD.quote IS DISTINCT FROM NEW.quote)
        EXECUTE FUNCTION public.audit_open_shift_quote_change()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER open_shift_quote_audit ON public.open_shift_claims")
    op.execute("DROP FUNCTION public.audit_open_shift_quote_change()")
