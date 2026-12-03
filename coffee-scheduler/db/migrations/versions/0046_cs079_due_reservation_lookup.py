"""Index due pending reservations for incremental expiry jobs."""

from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX idx_open_shift_claims_due_pending
        ON public.open_shift_claims (tenant_id, expires_at, id) WHERE status = 'pending'
    """)


def downgrade() -> None:
    op.execute("DROP INDEX public.idx_open_shift_claims_due_pending")
