"""Append-only decision metadata and links to the grants used by each decision."""

from alembic import op

revision = "core_0003"
down_revision = "core_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Links can outlive regional log retention. Never pin an expired activity row.
    op.execute("""
        ALTER TABLE public.group_settings ADD COLUMN audit_id uuid;
        ALTER TABLE public.ai_consents ADD COLUMN audit_id uuid;
        ALTER TABLE public.activity_log
            ADD COLUMN request_id text CHECK (request_id ~ '^[0-9a-f]{32}$'),
            ADD COLUMN policy_version varchar(32),
            ADD COLUMN scope varchar(64),
            ADD COLUMN enabled boolean,
            ADD COLUMN allow_non_regional boolean,
            ADD COLUMN backend_id varchar(64),
            ADD COLUMN reason varchar(64),
            ADD COLUMN basis_ids uuid[],
            ADD COLUMN binding_hash text;
        CREATE UNIQUE INDEX idx_activity_request_event
            ON public.activity_log (group_id, request_id, event) WHERE request_id IS NOT NULL;
        CREATE INDEX idx_activity_history ON public.activity_log (group_id, created_at DESC, id DESC);
        DROP INDEX public.idx_activity_log_group_created;
    """)


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
