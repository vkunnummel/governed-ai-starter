"""Give new and existing notes a revision for conditional saves."""

from alembic import op

revision = "starter_0002"
down_revision = "starter_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.notes ADD COLUMN revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0)"
    )


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
