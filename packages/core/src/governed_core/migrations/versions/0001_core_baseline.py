"""Core baseline schema: tenant FORCE RLS tables, system token/limit tables, and runtime grants.

Revision ID: core_0001
Revises: None
"""

from __future__ import annotations

from alembic import op
from governed_core.migrations.helpers import enable_tenant_rls, grant_runtime

revision = "core_0001"
down_revision = None
branch_labels = ("core",)
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.app_current_group() RETURNS uuid
        LANGUAGE sql STABLE AS $$
            SELECT NULLIF(current_setting('app.group_id', true), '')::uuid
        $$;

        CREATE OR REPLACE FUNCTION public.app_can_see(target uuid) RETURNS boolean
        LANGUAGE sql STABLE AS $$
            SELECT target = public.app_current_group()
        $$;
        """
    )

    # --- Tenant-scoped tables (all enforce ENABLE + FORCE ROW LEVEL SECURITY) ---
    op.execute(
        """
        CREATE TABLE public.groups (
            id uuid PRIMARY KEY,
            group_type text NOT NULL,
            name bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE public.members (
            id uuid PRIMARY KEY,
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            username text NOT NULL,
            display_name bytea NOT NULL,
            role text NOT NULL,
            passphrase_hash text NULL,
            removed_at timestamptz NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (group_id, id),
            UNIQUE (group_id, username)
        );

        CREATE TABLE public.group_settings (
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            key text NOT NULL,
            value boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (group_id, key)
        );

        CREATE TABLE public.activity_log (
            id uuid PRIMARY KEY,
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            actor_id uuid NULL,
            event text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (group_id, actor_id) REFERENCES public.members(group_id, id) ON DELETE SET NULL (actor_id)
        );
        CREATE INDEX idx_activity_log_group_created ON public.activity_log (group_id, created_at DESC);

        CREATE TABLE public.ai_consents (
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            member_id uuid NOT NULL,
            scope text NOT NULL CHECK (scope ~ '^[a-z][a-z0-9_]{0,63}$'),
            granted boolean NOT NULL DEFAULT false,
            allow_non_regional boolean NOT NULL DEFAULT false,
            policy_version text NOT NULL DEFAULT '1' CHECK (char_length(policy_version) BETWEEN 1 AND 32),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (group_id, member_id, scope),
            CHECK (NOT allow_non_regional OR granted),
            FOREIGN KEY (group_id, member_id) REFERENCES public.members(group_id, id) ON DELETE CASCADE
        );

        CREATE TABLE public.trash (
            id uuid PRIMARY KEY,
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            kind text NOT NULL,
            label bytea NOT NULL,
            payload bytea NOT NULL,
            deleted_by uuid NULL,
            deleted_at timestamptz NOT NULL DEFAULT now(),
            purge_after timestamptz NOT NULL,
            FOREIGN KEY (group_id, deleted_by) REFERENCES public.members(group_id, id) ON DELETE SET NULL (deleted_by)
        );
        CREATE INDEX idx_trash_group_deleted ON public.trash (group_id, deleted_at DESC);
        CREATE INDEX idx_trash_group_purge ON public.trash (group_id, purge_after);
        """
    )

    enable_tenant_rls("groups", column="id", policy_name="own_group")
    for tbl in ("members", "group_settings", "activity_log", "ai_consents", "trash"):
        enable_tenant_rls(tbl)

    # --- System-scoped tables (zero-PII tenant directory, hashed tokens, and rate limits) ---
    op.execute(
        """
        CREATE TABLE public.tenant_index (
            group_id uuid PRIMARY KEY REFERENCES public.groups(id) ON DELETE CASCADE,
            created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE public.sessions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            member_id uuid NOT NULL,
            token_hash text NOT NULL UNIQUE,
            created_at timestamptz NOT NULL DEFAULT now(),
            last_seen timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            FOREIGN KEY (group_id, member_id) REFERENCES public.members(group_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_sessions_expires_at ON public.sessions (expires_at);
        CREATE INDEX idx_sessions_group_member ON public.sessions (group_id, member_id);

        CREATE TABLE public.export_tokens (
            token_hash text PRIMARY KEY,
            group_id uuid NOT NULL REFERENCES public.groups(id) ON DELETE CASCADE,
            member_id uuid NOT NULL,
            expires_at timestamptz NOT NULL,
            FOREIGN KEY (group_id, member_id) REFERENCES public.members(group_id, id) ON DELETE CASCADE
        );
        CREATE INDEX idx_export_tokens_expires ON public.export_tokens (expires_at);

        CREATE TABLE public.lockouts (
            key_hash text PRIMARY KEY,
            failures integer NOT NULL DEFAULT 0,
            locks integer NOT NULL DEFAULT 0,
            locked_until timestamptz NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_lockouts_updated_at ON public.lockouts (updated_at);

        CREATE TABLE public.rate_windows (
            key_hash text PRIMARY KEY,
            count integer NOT NULL DEFAULT 0,
            started_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX idx_rate_windows_started_at ON public.rate_windows (started_at);
        """
    )

    for tbl in (
        "groups",
        "members",
        "group_settings",
        "ai_consents",
        "trash",
        "tenant_index",
        "sessions",
        "export_tokens",
        "lockouts",
        "rate_windows",
    ):
        grant_runtime(tbl)
    # activity_log is append-only for app_runtime (pruning goes through SECURITY DEFINER helper).
    grant_runtime("activity_log", "SELECT, INSERT")

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.prune_activity_log(target uuid, keep_days integer)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
        BEGIN
            IF keep_days < 30 OR keep_days > 3650 THEN
                RAISE EXCEPTION 'keep_days must be between 30 and 3650';
            END IF;
            DELETE FROM public.activity_log
            WHERE group_id = target
              AND created_at < now() - make_interval(days => keep_days);
        END;
        $$;
        REVOKE ALL ON FUNCTION public.prune_activity_log(uuid, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.prune_activity_log(uuid, integer) TO app_runtime;
        """
    )


def downgrade() -> None:
    raise RuntimeError("Forward-only migrations: restore from an encrypted backup instead of downgrading.")
