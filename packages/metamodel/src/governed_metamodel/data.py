"""Declarative data catalogue: tables, column classifications, and AI-readability rules.

Every persistent table and column is classified once as ``plain``, ``encrypted``,
or ``secret``. Secret columns (hashes, tokens, credentials) are structurally
unreadable by AI capabilities and never exported.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from governed_metamodel.secret_files import validate_ident

ColumnKind = Literal["plain", "encrypted", "secret"]
VALID_ENCRYPTED_KINDS: frozenset[str] = frozenset({"text", "json", "bytes"})


@dataclass(frozen=True)
class FieldRef:
    """Reference to a single ``(table, column)`` pair in a Catalogue."""

    table: str
    column: str

    def __post_init__(self) -> None:
        validate_ident(self.table, "table name")
        validate_ident(self.column, "column name")

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


@dataclass(frozen=True)
class TableSpec:
    """Machine-readable schema and privacy classification for one table."""

    name: str
    scope: str
    purpose: str
    plain: tuple[str, ...] = ()
    encrypted: Mapping[str, str] = field(default_factory=dict)
    secret: tuple[str, ...] = ()
    owner_column: str | None = None
    subject_columns: tuple[str, ...] = ()
    export: bool = True
    export_scope: str | None = None
    kept: str = "until deleted"
    default_sensitivity: str | None = None

    def __post_init__(self) -> None:
        validate_ident(self.name, "table name")
        if self.scope not in ("tenant", "system"):
            raise ValueError(f"table {self.name!r} scope must be 'tenant' or 'system'")
        if not self.purpose or not self.purpose.strip():
            raise ValueError(f"table {self.name!r} must declare a non-empty purpose")

        plain = tuple(self.plain)
        secret = tuple(self.secret)
        encrypted = MappingProxyType(dict(self.encrypted))
        subject_columns = tuple(self.subject_columns)

        object.__setattr__(self, "plain", plain)
        object.__setattr__(self, "secret", secret)
        object.__setattr__(self, "encrypted", encrypted)
        object.__setattr__(self, "subject_columns", subject_columns)

        for col in (*plain, *encrypted.keys(), *secret):
            validate_ident(col, f"column name on table {self.name!r}")
        for col, kind in encrypted.items():
            if kind not in VALID_ENCRYPTED_KINDS:
                raise ValueError(
                    f"table {self.name!r} column {col!r} uses invalid encrypted kind {kind!r} "
                    f"(expected one of {sorted(VALID_ENCRYPTED_KINDS)})"
                )

        plain_set, enc_set, sec_set = set(plain), set(encrypted.keys()), set(secret)
        if len(plain_set) != len(plain) or len(sec_set) != len(secret):
            raise ValueError(f"table {self.name!r} contains duplicate column names")
        overlap = (plain_set & enc_set) | (plain_set & sec_set) | (enc_set & sec_set)
        if overlap:
            raise ValueError(
                f"table {self.name!r} classifies columns in multiple buckets: {sorted(overlap)}"
            )
        all_cols = plain_set | enc_set | sec_set
        if not all_cols:
            raise ValueError(f"table {self.name!r} must declare at least one column")

        if self.owner_column is not None:
            if self.owner_column not in all_cols:
                raise ValueError(
                    f"table {self.name!r} owner_column {self.owner_column!r} is not a declared column"
                )
            if self.owner_column in sec_set:
                raise ValueError(
                    f"table {self.name!r} owner_column {self.owner_column!r} cannot be secret"
                )

        for col in subject_columns:
            if col not in all_cols:
                raise ValueError(
                    f"table {self.name!r} subject column {col!r} is not a declared column"
                )
            if col in sec_set:
                raise ValueError(
                    f"table {self.name!r} subject column {col!r} cannot be secret"
                )

        if self.export and not self.export_scope:
            raise ValueError(
                f"table {self.name!r} has export=True but no export_scope declared"
            )

    @property
    def columns(self) -> frozenset[str]:
        return frozenset(self.plain) | frozenset(self.encrypted.keys()) | frozenset(self.secret)

    def column_kind(self, column: str) -> ColumnKind:
        if column in self.plain:
            return "plain"
        if column in self.encrypted:
            return "encrypted"
        if column in self.secret:
            return "secret"
        raise KeyError(f"unknown column {column!r} on table {self.name!r}")

    def is_ai_readable(self, column: str) -> bool:
        """Return True iff ``column`` exists on this table and is not classified as secret."""
        return column in self.columns and column not in self.secret


@dataclass(frozen=True)
class Catalogue:
    """Immutable composed data catalogue across base platform and editions."""

    tables: Mapping[str, TableSpec]
    export_scopes: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        tables = MappingProxyType(dict(self.tables))
        scopes = frozenset(self.export_scopes)
        object.__setattr__(self, "tables", tables)
        object.__setattr__(self, "export_scopes", scopes)

        for key, spec in tables.items():
            if key != spec.name:
                raise ValueError(
                    f"catalogue key {key!r} does not match TableSpec.name {spec.name!r}"
                )
            if spec.export and scopes and spec.export_scope not in scopes:
                raise ValueError(
                    f"table {spec.name!r} uses undeclared export_scope {spec.export_scope!r}"
                )

    @classmethod
    def from_tables(
        cls,
        tables: tuple[TableSpec, ...] | list[TableSpec],
        export_scopes: frozenset[str] | tuple[str, ...] = frozenset(),
    ) -> Catalogue:
        mapping: dict[str, TableSpec] = {}
        for table in tables:
            if table.name in mapping:
                raise ValueError(f"duplicate table in catalogue: {table.name!r}")
            mapping[table.name] = table
        return cls(tables=mapping, export_scopes=frozenset(export_scopes))

    @classmethod
    def compose(cls, *catalogues: Catalogue) -> Catalogue:
        """Compose multiple catalogues, rejecting duplicate tables and unknown export scopes."""
        merged_tables: dict[str, TableSpec] = {}
        merged_scopes: set[str] = set()
        for cat in catalogues:
            merged_scopes.update(cat.export_scopes)
            for name, spec in cat.tables.items():
                if name in merged_tables:
                    raise ValueError(f"cannot compose catalogues: duplicate table {name!r}")
                merged_tables[name] = spec
        return cls(tables=merged_tables, export_scopes=frozenset(merged_scopes))

    def resolve(self, ref: FieldRef) -> tuple[TableSpec, ColumnKind]:
        """Resolve a ``FieldRef`` to ``(TableSpec, ColumnKind)`` or raise KeyError."""
        if ref.table not in self.tables:
            raise KeyError(f"unknown table in catalogue: {ref.table!r}")
        table = self.tables[ref.table]
        return table, table.column_kind(ref.column)

    def is_ai_readable(self, ref: FieldRef) -> bool:
        """Return True iff ``ref`` exists in the catalogue and is not a secret column."""
        if ref.table not in self.tables:
            return False
        return self.tables[ref.table].is_ai_readable(ref.column)
