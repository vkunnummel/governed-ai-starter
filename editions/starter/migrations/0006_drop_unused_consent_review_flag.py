"""Drop the unused consent_review_required column superseded by starter_0004 consent_history."""

from alembic import op

revision = "starter_0006"
down_revision = "starter_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE public.notes DROP COLUMN IF EXISTS consent_review_required")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
