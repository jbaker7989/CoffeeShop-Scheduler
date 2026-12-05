"""Store the optional structured USD premium separately from the rule threshold."""

from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.labor_rules ADD COLUMN IF NOT EXISTS premium_amount_usd NUMERIC")


def downgrade() -> None:
    op.execute("ALTER TABLE public.labor_rules DROP COLUMN IF EXISTS premium_amount_usd")
