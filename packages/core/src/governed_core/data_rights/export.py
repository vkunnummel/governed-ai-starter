"""Open, human-readable GDPR ZIP export generated straight from the active Catalogue."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from governed_core import catalogue, db, registry, web
from governed_core.ai import consents as ai_consents
from governed_core.groups import db as groups_db

MAX_CONCURRENT_EXPORTS = 4
ACTIVITY_EXPORT_LIMIT = 5000

_export_sem = threading.BoundedSemaphore(MAX_CONCURRENT_EXPORTS)
_group_lock = threading.Lock()
_active_groups: set[UUID] = set()


@contextmanager
def _export_slot(group_id: UUID):
    if not _export_sem.acquire(blocking=False):
        raise web.too_many_tries(15, "Export service is busy; please retry shortly")
    try:
        with _group_lock:
            if group_id in _active_groups:
                raise web.ApiError(429, "export_in_progress", "An export is already running for this workspace")
            _active_groups.add(group_id)
        try:
            yield
        finally:
            with _group_lock:
                _active_groups.discard(group_id)
    finally:
        _export_sem.release()


def build_export_zip(me: dict[str, Any], *, conn: Any = None) -> bytes:
    """Build a decrypted, open-format ZIP archive (README.txt + data.json) for the workspace."""
    gid = me["group_id"]
    ed = registry.edition()
    with _export_slot(gid):
        with db.connect(gid, conn=conn) as c:
            activity_rows = c.execute(
                """
                SELECT id, actor_id, event, created_at
                FROM activity_log WHERE group_id = %s
                ORDER BY created_at DESC LIMIT %s
                """,
                (gid, ACTIVITY_EXPORT_LIMIT),
            ).fetchall()
            data: dict[str, Any] = {
                "exported_at": datetime.now(UTC).isoformat(),
                "edition": ed.name,
                "workspace": {"id": str(gid), "name": me.get("group_name", ""), "type": ed.group_type},
                "members": [
                    {
                        "id": str(m["id"]),
                        "username": m["username"],
                        "display_name": m["display_name"],
                        "role": m["role"],
                    }
                    for m in groups_db.list_members(gid, conn=c)
                ],
                "switches": groups_db.list_settings(gid, conn=c),
                "my_ai_consents": ai_consents.list_consents(gid, me["id"], conn=c),
                "activity_log": [
                    {
                        "id": str(r["id"]),
                        "actor_id": str(r["actor_id"]) if r["actor_id"] else None,
                        "event": r["event"],
                        "created_at": r["created_at"].isoformat(),
                    }
                    for r in activity_rows
                ],
                "edition_data": {},
            }
            for scope_name, collector in ed.export.scopes.items():
                data["edition_data"][scope_name] = collector(c, me)

        readme_text = (
            ed.export.readme(data)
            if ed.export.readme
            else (
                f"Workspace Data Export ({ed.name})\n"
                f"Exported at: {data['exported_at']}\n\n"
                "data.json contains all decrypted records exported in open JSON format.\n"
                f"Registered tables: {', '.join(sorted(catalogue.TABLES))}\n"
            )
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README.txt", readme_text)
            zf.writestr("data.json", json.dumps(data, indent=2, default=str))
        return buf.getvalue()
