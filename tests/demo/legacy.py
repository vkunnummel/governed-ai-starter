"""Seed a disposable database at core_0001 + starter_0001 before upgrading to heads."""

import json
import secrets
import uuid

from governed_core import db, regions, registry, rules
from governed_core.ai import consents
from governed_core.data_rights import trash as trash_mod
from governed_metamodel import load_secret_files
from starter.edition import EDITION

load_secret_files()
registry.install(EDITION, active_region=regions.install("strict_default"))

password = secrets.token_urlsafe(16)
gid = uuid.uuid4()
mid = uuid.uuid4()
pw_hash = rules.hash_secret(password)
ids = {}

with db.connect(gid) as c:
    c.execute(
        "INSERT INTO groups (id, group_type, name) VALUES (%s, %s, %s)",
        (gid, EDITION.group_type, db.seal("groups", "name", "Before upgrade", gid, gid)),
    )
    c.execute("INSERT INTO tenant_index (group_id) VALUES (%s)", (gid,))
    c.execute(
        """INSERT INTO members (id, group_id, username, display_name, role, passphrase_hash)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (mid, gid, "legacy", db.seal("members", "display_name", "Dana", gid, mid), EDITION.owner_role, pw_hash),
    )
    c.execute(
        "INSERT INTO activity_log (id, group_id, actor_id, event) VALUES (%s, %s, %s, %s)",
        (uuid.uuid4(), gid, mid, "group_created"),
    )
    c.execute(
        "INSERT INTO group_settings (group_id, key, value) VALUES (%s, %s, %s)",
        (gid, "assistant_enabled", True),
    )
    c.execute(
        """INSERT INTO ai_consents (group_id, member_id, scope, granted, allow_non_regional, policy_version)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (gid, mid, "ai_assistant", True, False, consents.POLICY_VERSION),
    )
    for title in ("Original plan", "Archived plan"):
        nid = uuid.uuid4()
        c.execute(
            """INSERT INTO notes (id, group_id, owner_id, visibility, title, body, tags)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (
                nid,
                gid,
                mid,
                "private",
                db.seal("notes", "title", title, gid, nid),
                db.seal("notes", "body", f"{title} · café 📌", gid, nid),
                db.seal("notes", "tags", ["legacy"], gid, nid),
            ),
        )
        ids[title] = str(nid)
    archived_id = uuid.UUID(ids["Archived plan"])
    snap = c.execute(
        "SELECT to_jsonb(n) AS snap FROM notes n WHERE id = %s AND group_id = %s",
        (archived_id, gid),
    ).fetchone()["snap"]
    trash_mod.put_in_trash(
        gid,
        kind="note",
        label="Archived plan",
        deleted_by=mid,
        rows_by_table={"notes": [snap]},
        conn=c,
    )
    c.execute("DELETE FROM notes WHERE id = %s AND group_id = %s", (archived_id, gid))
    row = c.execute("SELECT title, body FROM notes").fetchone()
    trash = c.execute("SELECT label, payload FROM trash").fetchone()
    assert b"Original plan" not in row["title"] + row["body"]
    assert b"Archived plan" not in trash["label"] + trash["payload"]

print(json.dumps({"login": {"group_id": str(gid), "username": "legacy", "passphrase": password}, "ids": ids}))
