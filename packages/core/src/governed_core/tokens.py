"""Shared ephemeral hashed-token store validated strictly against catalogue.TABLES."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from governed_core import catalogue, db


def _validated_columns(table: str, columns: Sequence[str]) -> tuple[str, ...]:
    spec = catalogue.TABLES.get(table)
    if spec is None or spec.scope != "system" or "expires_at" not in spec.columns:
        raise ValueError(f"{table!r} is not an ephemeral system token table")
    for col in columns:
        if col not in spec.columns:
            raise ValueError(f"unknown column {col!r} on table {table!r}")
    return tuple(columns)


def store_token(
    table: str,
    values: Mapping[str, Any],
    seconds: float,
    *,
    conn: Any = None,
) -> None:
    """Prune expired rows and insert a new ephemeral token row."""
    from psycopg import sql

    cols = _validated_columns(table, list(values.keys()))
    with db.connect(conn=conn) as c:
        c.execute(
            sql.SQL("DELETE FROM {} WHERE expires_at <= clock_timestamp()").format(
                sql.Identifier(table)
            )
        )
        col_ids = sql.SQL(", ").join(sql.Identifier(col) for col in cols)
        placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in cols)
        query = sql.SQL(
            "INSERT INTO {} ({}, expires_at) VALUES ({}, clock_timestamp() + make_interval(secs => %s::float8))"
        ).format(sql.Identifier(table), col_ids, placeholders)
        c.execute(query, (*[values[col] for col in cols], float(seconds)))


def take_token(
    table: str,
    returning: Sequence[str],
    where: Mapping[str, Any],
    *,
    conn: Any = None,
) -> dict[str, Any] | None:
    """Atomically consume a single-use token, returning None if missing or expired."""
    from psycopg import sql

    ret_cols = _validated_columns(table, list(returning))
    where_cols = _validated_columns(table, list(where.keys()))
    ret_sql = sql.SQL(", ").join(sql.Identifier(col) for col in ret_cols)
    where_sql = sql.SQL(" AND ").join(
        sql.SQL("{} = %s").format(sql.Identifier(col)) for col in where_cols
    )
    query = sql.SQL(
        "DELETE FROM {} WHERE {} RETURNING {}, (expires_at > clock_timestamp()) AS _valid"
    ).format(sql.Identifier(table), where_sql, ret_sql)
    with db.connect(conn=conn) as c:
        row = c.execute(query, tuple(where[col] for col in where_cols)).fetchone()
    if not row or not row.pop("_valid", False):
        return None
    return row
