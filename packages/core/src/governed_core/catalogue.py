"""Declarative data catalogue: single source of truth for RLS, encryption, privacy, export, and AI."""

from __future__ import annotations

from collections.abc import Mapping

from governed_metamodel.data import Catalogue, TableSpec

# Alias kept for ergonomic edition definitions; Table IS M2 TableSpec (zero duplicate wrapper).
Table = TableSpec

CORE_EXPORT_SCOPES: frozenset[str] = frozenset({"tenant", "own", "activity"})
IGNORED: frozenset[str] = frozenset({"alembic_version"})

CORE_TABLES: dict[str, TableSpec] = {
    # --- Tenant-scoped tables (all enforce ENABLE + FORCE ROW LEVEL SECURITY) ---
    "groups": TableSpec(
        name="groups",
        scope="tenant",
        purpose="Workspace / tenant metadata",
        plain=("id", "group_type", "created_at"),
        encrypted={"name": "text"},
        export=True,
        export_scope="tenant",
    ),
    "members": TableSpec(
        name="members",
        scope="tenant",
        purpose="Workspace members and roles",
        plain=("id", "group_id", "username", "role", "removed_at", "created_at"),
        encrypted={"display_name": "text"},
        secret=("passphrase_hash",),
        owner_column="id",
        export=True,
        export_scope="tenant",
    ),
    "group_settings": TableSpec(
        name="group_settings",
        scope="tenant",
        purpose="Per-workspace feature switches",
        plain=("group_id", "key", "value", "updated_at", "audit_id"),
        export=True,
        export_scope="tenant",
    ),
    "activity_log": TableSpec(
        name="activity_log",
        scope="tenant",
        purpose="Append-only security and data-rights audit trail",
        plain=(
            "id", "group_id", "actor_id", "event", "created_at", "request_id", "policy_version",
            "scope", "enabled", "allow_non_regional", "backend_id", "reason", "basis_ids",
        ),
        secret=("binding_hash",),
        export=True,
        export_scope="activity",
        kept="regional retention window",
    ),
    "ai_consents": TableSpec(
        name="ai_consents",
        scope="tenant",
        purpose="Per-member explicit revocable AI consents",
        plain=("group_id", "member_id", "scope", "granted", "allow_non_regional", "policy_version", "updated_at", "server_issued", "audit_id"),
        owner_column="member_id",
        export=True,
        export_scope="own",
        kept=(
            "The latest decision, including a withdrawal, is kept until replaced, member removal or "
            "workspace deletion. Consent events in activity_log follow its separate regional retention period."
        ),
    ),
    "trash": TableSpec(
        name="trash",
        scope="tenant",
        purpose="Encrypted 7-day undo bin for deleted edition records",
        plain=("id", "group_id", "kind", "deleted_by", "deleted_at", "purge_after"),
        encrypted={"label": "text", "payload": "bytes"},
        export=False,
        kept="7 days",
    ),
    # --- System-scoped tables (zero-PII tenant directory, hashed tokens, and rate limits) ---
    "cleanup_status": TableSpec(
        name="cleanup_status",
        scope="system",
        purpose="Aggregate retention sweep results and freshness across app workers",
        plain=(
            "singleton", "created_at", "last_finished_at", "last_success_at",
            "last_workspace_failures", "last_system_failure", "failed_sweeps",
        ),
        export=False,
        kept="One current summary and a cumulative failure count for the installation",
    ),
    "tenant_index": TableSpec(
        name="tenant_index",
        scope="system",
        purpose="Zero-PII tenant UUID directory for background retention sweeps",
        plain=("group_id", "created_at"),
        export=False,
        kept="until workspace deleted",
    ),
    "sessions": TableSpec(
        name="sessions",
        scope="system",
        purpose="Active authenticated member sessions",
        plain=("id", "group_id", "member_id", "created_at", "last_seen", "expires_at"),
        secret=("token_hash",),
        owner_column="member_id",
        export=False,
        kept="until sign-out or expiry",
    ),
    "export_tokens": TableSpec(
        name="export_tokens",
        scope="system",
        purpose="Short-lived single-use download tokens for GDPR ZIP exports",
        plain=("group_id", "member_id", "expires_at"),
        secret=("token_hash",),
        owner_column="member_id",
        export=False,
        kept="5 minutes",
    ),
    "lockouts": TableSpec(
        name="lockouts",
        scope="system",
        purpose="Exponential authentication failure lockouts",
        plain=("failures", "locks", "locked_until", "updated_at"),
        secret=("key_hash",),
        export=False,
        kept="1 day",
    ),
    "rate_windows": TableSpec(
        name="rate_windows",
        scope="system",
        purpose="Fixed-window API rate-limit counters",
        plain=("count", "started_at"),
        secret=("key_hash",),
        export=False,
        kept="1 day",
    ),
}

TABLES: dict[str, TableSpec] = dict(CORE_TABLES)


def compose_catalogue(
    edition_tables: Mapping[str, TableSpec] = (),
    extra_export_scopes: frozenset[str] = frozenset(),
) -> Catalogue:
    """Pure composition of CORE_TABLES + edition_tables into an M2 Catalogue (no global mutation)."""
    tables_dict = dict(edition_tables) if edition_tables else {}
    overlap = set(CORE_TABLES) & set(tables_dict)
    if overlap:
        raise ValueError(f"Edition tables collide with core tables: {sorted(overlap)}")
    for key, spec in tables_dict.items():
        if key != spec.name:
            raise ValueError(f"Edition table key {key!r} does not match TableSpec.name {spec.name!r}")
    merged = [*CORE_TABLES.values(), *tables_dict.values()]
    return Catalogue.from_tables(merged, export_scopes=CORE_EXPORT_SCOPES | extra_export_scopes)


def install(
    edition_tables: Mapping[str, TableSpec],
    extra_export_scopes: frozenset[str] = frozenset(),
) -> None:
    """Install validated edition tables into the active runtime catalogue."""
    cat = compose_catalogue(edition_tables, extra_export_scopes)
    TABLES.clear()
    TABLES.update(cat.tables)


def tenant_tables() -> frozenset[str]:
    return frozenset(name for name, spec in TABLES.items() if spec.scope == "tenant")


def encrypted_columns(table: str) -> dict[str, str]:
    return dict(TABLES[table].encrypted)


def to_metamodel_catalogue(extra_export_scopes: frozenset[str] = frozenset()) -> Catalogue:
    return Catalogue.from_tables(list(TABLES.values()), export_scopes=CORE_EXPORT_SCOPES | extra_export_scopes)
