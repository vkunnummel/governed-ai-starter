"""Generic edition-extensible decrypted search router."""

from __future__ import annotations

from fastapi import APIRouter, Query

from governed_core import db, deps, limits, registry, roles, web

router = APIRouter()


@router.get("/search")
def search(me: deps.Me, q: str = Query(min_length=2, max_length=120)) -> dict:
    if wait := limits.hit_rate("search_member", str(me["id"]), limit=60, window_seconds=60):
        raise web.too_many_tries(wait)
    if wait := limits.hit_rate("search_group", str(me["group_id"]), limit=120, window_seconds=60):
        raise web.too_many_tries(wait)

    query = q.strip()
    if len(query) < 2:
        raise web.ApiError(422, "invalid_input", "Search query must be at least 2 characters")
    results: dict[str, list[dict]] = {}
    with db.connect(me["group_id"]) as c:
        for provider in registry.edition().search:
            if provider.permission and not roles.can(me, provider.permission):
                continue
            results[provider.type] = provider.search(c, me, query)[:40]
    return {"query": query, "results": results}
