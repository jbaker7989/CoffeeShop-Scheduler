"""Index the scoped day lookup used for retrospective assessments."""

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX idx_store_actual_supervision_reviews_day
        ON public.store_actual_supervision_reviews (tenant_id, local_day, location_id, revision DESC)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX public.idx_store_actual_supervision_reviews_day")
