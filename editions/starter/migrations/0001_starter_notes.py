"""Starter edition schema: encrypted tenant-scoped notes table with FORCE RLS.

Revision ID: starter_0001
Revises: None
"""

from __future__ import annotations

from alembic import op
from governed_core.migrations.helpers import enable_tenant_rls, grant_runtime

revision = "starter_0001"
down_revision = None
branch_labels = ("starter",)
depends_on = "core_0001"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.notes (
            id uuid PRIMARY KEY,
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            owner_id uuid NOT NULL,
            visibility text NOT NULL CHECK (visibility IN ('private', 'shared', 'restricted')),
            title bytea NOT NULL,
            body bytea NOT NULL,
            tags bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (group_id, owner_id) REFERENCES public.members(group_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_notes_group_updated ON public.notes (group_id, updated_at DESC);
        """
    )
    enable_tenant_rls("notes")
    grant_runtime("notes")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
