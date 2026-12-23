"""Prevent implicit note deletion when removing a member."""

from alembic import op

revision = "starter_0003"
down_revision = "starter_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NO ACTION checks at statement end. Deleting a workspace can still cascade
    # through its own foreign keys to both notes and members in one statement.
    op.execute(
        """
        ALTER TABLE public.notes
            DROP CONSTRAINT notes_group_id_owner_id_fkey,
            ADD CONSTRAINT notes_group_id_owner_id_fkey
                FOREIGN KEY (group_id, owner_id) REFERENCES public.members(group_id, id)
                ON DELETE NO ACTION,
            ADD COLUMN consent_review_required boolean NOT NULL DEFAULT false
        """
    )
    op.execute("CREATE INDEX idx_notes_group_owner ON public.notes (group_id, owner_id)")


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
