"""Audit visibility, snapshot consistency, and ZIP completion at the HTTP boundary."""

import asyncio
import io
import json
import zipfile

from governed_core import db, web
from governed_core.ai import consents
from governed_core.data_rights import export
from governed_core.groups import db as groups
from preview_helpers import approve


async def download(client, password):
    token = await client.post("group/export", json={"passphrase": password})
    token.raise_for_status()
    response = await client.get(client.base_url.join(token.json()["download_url"]))
    response.raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        return json.loads(archive.read("data.json")), json.loads(archive.read("manifest.json"))


def test_all_5004_rows_once_during_concurrent_changes(workspace, as_member, monkeypatch):
    _, gid, password = workspace
    with db.connect(gid) as c:
        existing = c.execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"]
        c.execute(
            """INSERT INTO activity_log (id, group_id, event, created_at)
               SELECT gen_random_uuid(), %s, 'fixture', now() FROM generate_series(1, %s)""",
            (gid, 5004 - existing),
        )
        expected = c.execute("SELECT id FROM activity_log ORDER BY created_at DESC, id DESC").fetchall()

    seen = []
    original = export._activity_pages

    def change_during_snapshot(conn, me):
        # A separate transaction commits both before the activity SELECT and between pages.
        groups.log_event(gid, None, "after_snapshot")
        for page in original(conn, me):
            if not seen:
                groups.log_event(gid, None, "between_pages")
            seen.append(len(page))
            yield page

    monkeypatch.setattr(export, "_activity_pages", change_during_snapshot)

    async def scenario():
        async with as_member("owner") as owner:
            data, manifest = await download(owner, password)
            rows = data["activity_log"]
            assert len(seen) > 1 and sum(seen) == len(rows) == 5004
            assert [r["id"] for r in rows] == [str(r["id"]) for r in expected]
            assert manifest["counts"]["activity_log"] == 5004
            assert manifest["snapshot_at"] == data["exported_at"]
            assert manifest["scope"]["activity_log"] == "workspace"
            assert manifest["activity_log"] == {
                "count": 5004, "truncated": False, "oldest": rows[-1]["created_at"],
                "newest": rows[0]["created_at"], "retention_days": 365,
            }
            assert (await owner.get("group/export/download")).status_code == 403
            with db.connect(gid) as c:
                events = c.execute("SELECT event FROM activity_log WHERE event <> 'fixture'").fetchall()
                assert [r["event"] for r in events].count("data_exported") == 1

    asyncio.run(scenario())


def test_failed_archive_never_records_success(workspace, as_member, monkeypatch):
    _, gid, password = workspace

    def fail(*args, **kwargs):
        raise web.ApiError(503, "export_failure", "Synthetic failure")

    monkeypatch.setattr(export.zipfile.ZipFile, "writestr", fail)

    async def scenario():
        async with as_member("owner") as owner:
            (await owner.post("group/export", json={"passphrase": password})).raise_for_status()
            assert (await owner.get("group/export/download")).status_code == 503
            assert (await owner.get("group/export/download")).status_code == 403
            with db.connect(gid) as c:
                assert not c.execute("SELECT 1 FROM activity_log WHERE event = 'data_exported'").fetchall()

    asyncio.run(scenario())


def test_editor_export_scope_and_empty_history(workspace, as_member):
    _, gid, password = workspace
    other_gid, _ = groups.create_group_with_owner(
        group_name="Unrelated", owner_username="other", owner_display_name="Other", passphrase=password,
    )
    try:
        groups.log_event(other_gid, None, "other_workspace_event")
        groups.add_member(gid, username="viewer", display_name="Viewer", role_name="managed",
                          passphrase=password, actor_id=groups.list_members(gid)[0]["id"])

        async def scenario():
            async with as_member("owner") as owner, as_member("editor") as editor, as_member("viewer") as viewer:
                assert (await viewer.post("group/export", json={"passphrase": password})).status_code == 403
                assert (await editor.post("group/export", json={})).status_code == 422
                (await owner.post("notes", json={"title": "Private record", "visibility": "private"})).raise_for_status()
                (await owner.post("notes", json={"title": "Shared record", "visibility": "shared"})).raise_for_status()
                data, manifest = await download(editor, password)
                assert manifest["scope"]["activity_log"] == "requester"
                assert not data["activity_log"] and not manifest["counts"]["activity_log"]
                assert manifest["activity_log"]["oldest"] is manifest["activity_log"]["newest"] is None
                assert manifest["counts"]["edition_data"] == {"notes": 1}
                assert [n["title"] for n in data["edition_data"]["notes"]] == ["Shared record"]
                owner_data, _ = await download(owner, password)
                assert "other_workspace_event" not in str(owner_data)
                assert len(owner_data["edition_data"]["notes"]) == 2

        asyncio.run(scenario())
    finally:
        groups.delete_group(other_gid)


def test_decision_history_correlates_review_dispatch_and_explicit_save(workspace, as_member, sent):
    _, gid, password = workspace
    grant = {"scope": "ai_assistant", "granted": True}
    private_fields = ["Sensitive title", "Secret body", "Edited prompt", "Review plan", "My proposal", password]

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            note = (await owner.post("notes", json={
                "title": private_fields[0], "body": private_fields[1], "visibility": "shared",
            })).json()
            url = "notes/" + note["id"]
            actions = url + "/assistant/actions/"
            private_fields.append(note["id"])
            assert (await owner.post(actions + "preview")).status_code == 403
            (await owner.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
            for user in owner, editor:
                (await user.put("me/ai-consent", json=grant)).raise_for_status()
            old = (await owner.post(actions + "preview")).json()
            (await editor.put("me/ai-consent", json={**grant, "granted": False})).raise_for_status()
            assert (await owner.post(actions + "execute", json=approve(old))).status_code == 403
            assert not sent
            (await editor.put("me/ai-consent", json=grant)).raise_for_status()
            reviewed = (await owner.post(actions + "preview", json={
                "prompt_text": private_fields[2], "revision": 1,
            })).json()
            private_fields.extend([old["preview_ref"], reviewed["preview_ref"]])
            result = (await owner.post(actions + "execute", json=approve(reviewed))).json()
            request_id = result["request_id"]
            assert request_id == sent[0]["request_id"]
            patch = {"revision": 1, "body": private_fields[4], "draft_request_id": request_id}
            other = (await owner.post("notes", json={"title": "Another"})).json()
            assert (await owner.patch("notes/" + other["id"], json=patch)).status_code == 409
            assert (await editor.patch(url, json=patch)).status_code == 409
            assert (await owner.patch(url, json={**patch, "draft_request_id": "0"*32})).status_code == 409
            assert (await owner.patch(url, json={"revision": 1, "draft_request_id": request_id})).status_code == 422
            assert (await owner.get(url)).json()["revision"] == 1
            (await editor.patch(url, json={"revision": 1, "body": "Manual edit"})).raise_for_status()
            assert (await owner.patch(url, json=patch)).status_code == 409
            before, _ = await download(owner, password)
            assert [r["event"] for r in before["activity_log"] if r["request_id"] == request_id] == [
                "ai_draft_generated", "ai_send_allowed",
            ]
            (await owner.patch(url, json={**patch, "revision": 2})).raise_for_status()
            assert (await owner.patch(url, json={**patch, "revision": 3})).status_code == 409
            assert (await owner.get(url)).json()["revision"] == 3
            data, _ = await download(owner, password)
            rows = data["activity_log"]
            assert all(value not in str(rows) for value in private_fields)
            assert "binding_hash" not in str(rows)
            with db.connect(gid) as c:
                stored = c.execute("SELECT * FROM activity_log").fetchall()
                assert all(value not in str(stored) for value in private_fields)
            by_id = {r["id"]: r for r in rows}
            chain = [r for r in rows if r["request_id"] == request_id]
            assert [r["event"] for r in chain] == ["ai_draft_saved", "ai_draft_generated", "ai_send_allowed"]
            assert all(r["backend_id"] == result["backend_id"] and
                       r["policy_version"] == consents.POLICY_VERSION for r in chain)
            basis = [by_id[i] for i in chain[-1]["basis_ids"]]
            assert [r["event"] for r in basis] == [
                "switch_updated", "ai_consent_updated", "ai_consent_updated", "ai_preview_allowed",
            ]
            assert all(r["enabled"] for r in basis[:3])
            assert any(r["reason"] == "assistant_off" for r in rows)
            denied = next(r for r in rows if r["event"] == "ai_execute_denied")
            assert denied["reason"] == "subject_consent_missing"
            assert any(by_id[i]["enabled"] is False for i in denied["basis_ids"])
            (await editor.post(actions + "preview")).raise_for_status()
            personal, _ = await download(editor, password)
            assert len(personal["activity_log"]) == 4
            assert all(r["actor_id"] != note["owner_id"] and not r["basis_ids"] for r in personal["activity_log"])
            assert request_id not in str(personal["activity_log"])

    asyncio.run(scenario())


def test_activity_only_download_skips_note_collection_and_excludes_member_data(workspace, as_member, monkeypatch):
    _, gid, password = workspace

    def unexpected(*args):
        raise AssertionError("An activity export must not collect note content")

    async def scenario():
        async with as_member("owner") as owner:
            (await owner.post("notes", json={"title": "Never include this private title"})).raise_for_status()
            (await owner.put("me/ai-consent", json={"scope": "ai_assistant", "granted": True})).raise_for_status()
            monkeypatch.setitem(export.registry.edition().export.scopes, "notes", unexpected)
            token = await owner.post("group/export?scope=activity", json={"passphrase": password})
            assert token.json()["scope"] == "activity"
            response = await owner.get("group/export/download?scope=workspace")
            response.raise_for_status()
            assert response.headers["X-Export-Scope"] == "activity"
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                data = json.loads(archive.read("data.json"))
                manifest = json.loads(archive.read("manifest.json"))
                assert set(data) == {"activity_log", "edition", "exported_at"}
                assert manifest["scope"] == {"activity_log": "workspace"}
                assert manifest["counts"] == {"activity_log": len(data["activity_log"])}
                assert data["activity_log"][0]["event"] == "ai_consent_updated"
                for name in archive.namelist():
                    text = archive.read(name).decode()
                    assert all(s not in text for s in ("Casey", "Never include", "Tia", "Demo", password))
            with db.connect(gid) as c:
                row = c.execute("SELECT scope FROM activity_log WHERE event = 'data_exported'").fetchone()
                assert row["scope"] == "activity"
            privacy = (await owner.get("privacy")).json()["tables"]
            assert next(t for t in privacy if t["name"] == "activity_log")["retention"] == "365 days"

    asyncio.run(scenario())
