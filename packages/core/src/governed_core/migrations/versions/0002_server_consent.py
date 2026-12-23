"""Distinguish policy versions assigned by the server from legacy client claims."""

from alembic import op

revision = "core_0002"
down_revision = "core_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Old clients could submit any version, including one matching the current policy.
    op.execute("ALTER TABLE public.ai_consents ADD COLUMN server_issued boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
