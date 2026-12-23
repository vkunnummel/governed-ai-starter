"""One-time references for approval of a Workspace Notes AI request."""

from alembic import op
from governed_core.migrations.helpers import enable_tenant_rls, grant_runtime

revision = "starter_0005"
down_revision = "starter_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.ai_previews (
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            binding_hash text NOT NULL,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (group_id, binding_hash)
        );
        CREATE INDEX idx_ai_previews_expiry ON public.ai_previews (group_id, expires_at);
        """
    )
    enable_tenant_rls("ai_previews")
    grant_runtime("ai_previews", privileges="SELECT, INSERT, DELETE")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
