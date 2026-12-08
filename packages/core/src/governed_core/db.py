"""PostgreSQL connection pool, transaction-local FORCE RLS scoping, and startup safety checks."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from governed_core import catalogue, crypto

__all__ = [
    "check_safe_to_run",
    "close_pool",
    "connect",
    "only_one_worker",
    "pool",
    "role_problems",
    "scope_to",
    "seal",
    "unseal",
    "unseal_row",
]

OWNER_SECRET_ENVS: tuple[str, ...] = ("MIGRATION_DATABASE_URL", "TEST_MIGRATION_DATABASE_URL")
ADVISORY_LOCK_KEY = 0x676F766169  # "govai"

_pool: Any = None
_scopes: dict[int, str | None] = {}


def pool() -> Any:
    """Return (and lazily create) the shared psycopg ConnectionPool."""
    global _pool
    if _pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        dsn = os.environ.get("DATABASE_URL", "").strip()
        if not dsn:
            raise RuntimeError("DATABASE_URL is not set")
        _pool = ConnectionPool(
            conninfo=dsn,
            min_size=1,
            max_size=12,
            kwargs={
                "row_factory": dict_row,
                "autocommit": True,
                "options": "-c TimeZone=UTC",
            },
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def scope_to(conn: Any, group_id: UUID | str) -> None:
    """Bind an unscoped transaction to ``group_id`` via transaction-local app.group_id."""
    gid = str(UUID(str(group_id)))
    existing = _scopes.get(id(conn))
    if existing is not None and existing != gid:
        raise RuntimeError("Attempted to re-scope database connection to a different tenant")
    conn.execute("SELECT set_config('app.group_id', %s, true)", (gid,))
    _scopes[id(conn)] = gid


@contextmanager
def connect(group_id: UUID | str | None = None, *, conn: Any = None) -> Iterator[Any]:
    """Yield a transactional DB connection scoped to ``group_id`` (when provided)."""
    if conn is not None:
        tracked = id(conn) in _scopes
        try:
            if group_id is not None:
                scope_to(conn, group_id)
            yield conn
        finally:
            if not tracked:
                _scopes.pop(id(conn), None)
        return

    with pool().connection() as raw_conn:
        try:
            with raw_conn.transaction():
                _scopes[id(raw_conn)] = None
                if group_id is not None:
                    scope_to(raw_conn, group_id)
                yield raw_conn
        finally:
            _scopes.pop(id(raw_conn), None)


@contextmanager
def only_one_worker() -> Iterator[bool]:
    """Acquire a non-blocking PostgreSQL session advisory lock for periodic background jobs."""
    with pool().connection() as raw_conn:
        row = raw_conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (ADVISORY_LOCK_KEY,)).fetchone()
        locked = bool(row and row["locked"])
        try:
            yield locked
        finally:
            if locked:
                raw_conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))


def role_problems(conn: Any) -> list[str]:
    """Verify the connected DB role is strictly least-privilege and every tenant table has FORCE RLS."""
    problems: list[str] = []
    for forbidden in OWNER_SECRET_ENVS:
        if os.environ.get(forbidden, "").strip():
            problems.append(f"{forbidden} must not be set in the running application environment")

    role_row = conn.execute(
        """
        SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls
        FROM pg_roles WHERE rolname = current_user
        """
    ).fetchone()
    if role_row:
        for flag in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolbypassrls"):
            if role_row[flag]:
                problems.append(f"database role must not have {flag}=true")

    owner_check = conn.execute(
        """
        SELECT DISTINCT tableowner FROM pg_tables
        WHERE schemaname = 'public' AND pg_has_role(current_user, tableowner, 'MEMBER')
        """
    ).fetchall()
    if owner_check:
        owners = [r["tableowner"] for r in owner_check]
        problems.append(f"app DB role is a member of table owner role(s): {owners}")

    rls_rows = conn.execute(
        """
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
               (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'r'
        """
    ).fetchall()
    by_name = {r["relname"]: r for r in rls_rows}

    for name, spec in catalogue.TABLES.items():
        if name not in by_name:
            problems.append(f"missing catalogue table: {name}")
            continue
        if spec.scope == "tenant":
            info = by_name[name]
            if not info["relrowsecurity"] or not info["relforcerowsecurity"] or info["policies"] < 1:
                problems.append(f"tenant table {name!r} lacks ENABLE + FORCE ROW LEVEL SECURITY policy")

    rogue = sorted(set(by_name) - set(catalogue.TABLES) - catalogue.IGNORED)
    if rogue:
        problems.append(f"uncatalogued database table(s) in public schema: {rogue}")

    return problems


def check_safe_to_run() -> None:
    """Fail closed at startup if DB privileges or RLS policies are misconfigured."""
    with connect() as conn:
        if problems := role_problems(conn):
            raise RuntimeError("Refusing to start with unsafe DB configuration:\n- " + "\n- ".join(problems))


def seal(table: str, column: str, value: Any, group_id: UUID | str, row_id: UUID | str) -> bytes | None:
    kind = catalogue.encrypted_columns(table)[column]
    aad = crypto.place(table, column, group_id, row_id)
    if kind == "text":
        return crypto.seal_text(value, aad)
    if kind == "json":
        return crypto.seal_json(value, aad)
    if kind == "bytes":
        return crypto.seal_bytes(value, aad)
    raise ValueError(f"unsupported encrypted column kind {kind!r} for {table}.{column}")


def unseal(table: str, column: str, blob: Any, group_id: UUID | str, row_id: UUID | str) -> Any:
    kind = catalogue.encrypted_columns(table)[column]
    aad = crypto.place(table, column, group_id, row_id)
    if kind == "text":
        return crypto.open_text(blob, aad)
    if kind == "json":
        return crypto.open_json(blob, aad)
    if kind == "bytes":
        return crypto.open_bytes(blob, aad)
    raise ValueError(f"unsupported encrypted column kind {kind!r} for {table}.{column}")


def unseal_row(table: str, row: dict[str, Any], *, group_col: str = "group_id", id_col: str = "id") -> dict[str, Any]:
    out = dict(row)
    gid = out[group_col]
    rid = out[id_col]
    for col in catalogue.encrypted_columns(table):
        if col in out:
            out[col] = unseal(table, col, out[col], gid, rid)
    return out
