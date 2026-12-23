"""Store encrypted note-specific consent history, including former subjects."""

from alembic import op

revision = "starter_0004"
down_revision = "starter_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL means unknown. Today's membership cannot reconstruct past revisions.
    op.execute("ALTER TABLE public.notes ADD COLUMN consent_history bytea")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
