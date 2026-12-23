"""PostgreSQL-backed exponential lockouts and atomic fixed-window rate limits."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from governed_core import crypto, db

MAX_TRIES = 5


def lockout_seconds(earlier_locks: int) -> int:
    """Exponential backoff starting at 60s, capped at 3600s."""
    return min(60 * (2 ** max(0, earlier_locks)), 3600)


def check_locked(kind: str, key: str, *, conn: Any = None) -> int:
    """Return remaining lockout seconds (>0) if key is currently locked, else 0."""
    key_hash = crypto.lookup_hash(f"{kind}:{key}")
    now = datetime.now(UTC)
    with db.connect(conn=conn) as c:
        row = c.execute(
            "SELECT locked_until FROM lockouts WHERE key_hash = %s",
            (key_hash,),
        ).fetchone()
    if row and row["locked_until"] and row["locked_until"] > now:
        return max(1, math.ceil((row["locked_until"] - now).total_seconds()))
    return 0


def try_attempt(kind: str, key: str, *, conn: Any = None) -> int:
    """Atomically record a failed attempt; return 0 if still allowed or remaining lock seconds."""
    key_hash = crypto.lookup_hash(f"{kind}:{key}")
    now = datetime.now(UTC)
    with db.connect(conn=conn) as c:
        # Ensure row exists before SELECT ... FOR UPDATE so concurrent first-attempts serialize cleanly.
        c.execute(
            """
            INSERT INTO lockouts (key_hash, failures, locks, locked_until, updated_at)
            VALUES (%s, 0, 0, NULL, %s)
            ON CONFLICT (key_hash) DO NOTHING
            """,
            (key_hash, now),
        )
        row = c.execute(
            "SELECT failures, locks, locked_until FROM lockouts WHERE key_hash = %s FOR UPDATE",
            (key_hash,),
        ).fetchone()
        if row and row["locked_until"] and row["locked_until"] > now:
            return max(1, math.ceil((row["locked_until"] - now).total_seconds()))

        failures = (row["failures"] if row else 0) + 1
        locks = row["locks"] if row else 0
        locked_until = None
        wait = 0
        if failures >= MAX_TRIES:
            wait = lockout_seconds(locks)
            locked_until = now + timedelta(seconds=wait)
            failures = 0
            locks += 1

        c.execute(
            """
            UPDATE lockouts
            SET failures = %s, locks = %s, locked_until = %s, updated_at = %s
            WHERE key_hash = %s
            """,
            (failures, locks, locked_until, now, key_hash),
        )
        return wait


def clear_attempts(kind: str, key: str, *, conn: Any = None) -> None:
    """Zero consecutive failures after an unlocked success while preserving lock history."""
    key_hash = crypto.lookup_hash(f"{kind}:{key}")
    now = datetime.now(UTC)
    with db.connect(conn=conn) as c:
        c.execute(
            "UPDATE lockouts SET failures = 0 WHERE key_hash = %s AND (locked_until IS NULL OR locked_until <= %s)",
            (key_hash, now),
        )


def hit_rate(kind: str, key: str, limit: int, window_seconds: int = 60, *, conn: Any = None) -> int:
    """Atomic fixed-window counter; returns 0 if allowed, else Retry-After seconds."""
    key_hash = crypto.lookup_hash(f"{kind}:{key}")
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=window_seconds)
    with db.connect(conn=conn) as c:
        row = c.execute(
            """
            INSERT INTO rate_windows (key_hash, count, started_at)
            VALUES (%s, 1, %s)
            ON CONFLICT (key_hash) DO UPDATE
            SET count = CASE WHEN rate_windows.started_at < %s THEN 1 ELSE rate_windows.count + 1 END,
                started_at = CASE WHEN rate_windows.started_at < %s THEN %s ELSE rate_windows.started_at END
            RETURNING count, started_at
            """,
            (key_hash, now, cutoff, cutoff, now),
        ).fetchone()
    if row["count"] <= limit:
        return 0
    remaining = (row["started_at"] + timedelta(seconds=window_seconds) - now).total_seconds()
    return max(1, math.ceil(remaining))
