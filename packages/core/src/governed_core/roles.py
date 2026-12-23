"""Category-driven role and permission helpers over the active Edition."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from governed_core import registry


def role_map() -> dict[str, registry.Role]:
    return {r.name: r for r in registry.edition().roles}


def valid_role(name: str) -> bool:
    return name in role_map()


def category_of(role_name: str) -> str | None:
    role = role_map().get(role_name)
    return str(role.category) if role else None


def is_managed(member_or_role: Mapping[str, Any] | str) -> bool:
    rname = member_or_role if isinstance(member_or_role, str) else str(member_or_role.get("role", ""))
    return category_of(rname) == registry.MANAGED


def is_owner(member_or_role: Mapping[str, Any] | str) -> bool:
    rname = member_or_role if isinstance(member_or_role, str) else str(member_or_role.get("role", ""))
    return category_of(rname) == registry.OWNER


def permissions_of(role_name: str) -> frozenset[str]:
    role = role_map().get(role_name)
    return role.permissions if role else frozenset()


def can(member: Mapping[str, Any], permission: str) -> bool:
    return permission in permissions_of(str(member.get("role", "")))
