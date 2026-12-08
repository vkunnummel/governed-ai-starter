"""Alembic migration helpers for tenant FORCE ROW LEVEL SECURITY and least-privilege grants."""

from __future__ import annotations

from alembic import op


def enable_tenant_rls(table: str, *, column: str = "group_id", policy_name: str = "tenant_only") -> None:
    """Enable and FORCE PostgreSQL Row-Level Security scoped to ``app.group_id``."""
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {policy_name} ON public.{table} "
        f"USING (public.app_can_see({column})) "
        f"WITH CHECK (public.app_can_see({column}))"
    )


def grant_runtime(table: str, privileges: str = "SELECT, INSERT, UPDATE, DELETE") -> None:
    """Grant explicit table privileges to the least-privilege ``app_runtime`` role."""
    op.execute(f"GRANT {privileges} ON TABLE public.{table} TO app_runtime")
