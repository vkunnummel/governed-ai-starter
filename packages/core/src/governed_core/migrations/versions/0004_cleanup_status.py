"""One aggregate cleanup result shared by all app workers, without tenant identifiers."""

from alembic import op
from governed_core.migrations.helpers import grant_runtime

revision = "core_0004"
down_revision = "core_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.cleanup_status (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            last_finished_at timestamptz,
            last_success_at timestamptz,
            last_workspace_failures integer NOT NULL DEFAULT 0 CHECK (last_workspace_failures >= 0),
            last_system_failure boolean NOT NULL DEFAULT false,
            failed_sweeps bigint NOT NULL DEFAULT 0 CHECK (failed_sweeps >= 0)
        );
        INSERT INTO public.cleanup_status DEFAULT VALUES;
    """)
    grant_runtime("cleanup_status", "SELECT, UPDATE")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
