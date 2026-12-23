"""HTTP regression tests for versioned notes and the preview-to-save workflow."""

import asyncio
import json

import httpx
import pytest
from governed_core import web
from governed_core.ai import runtime
from governed_core.groups import db as groups
from governed_metamodel import Veto
from preview_helpers import approve
from server.adapters import MAX_USER_INPUT_CHARS, StructuredLLMTask
from server.settings import Settings as AISettings
from starter.assistant.pipelines import MAX_PROMPT_BYTES, MAX_PROMPT_CHARS, scrub_override_prompt
from starter.notes import db as notes


def test_concurrent_saves_visibility_and_restore(as_member):
    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            response = await owner.post("notes", json={
                "title": "Plan", "body": "Original", "visibility": "shared", "tags": ["launch"],
            })
            assert response.status_code == 201
            note = response.json()
            path = "notes/" + note["id"]
            assert note["revision"] == (await editor.get("notes")).json()["notes"][0]["revision"] == 1
            for invalid in ({}, {"revision": True}, {"revision": 0}, {"revision": "1"}):
                assert (await owner.patch(path, json={**invalid, "body": "invalid"})).status_code == 422

            attempts = await asyncio.gather(
                owner.patch(path, json={"revision": 1, "body": "Ordinary edit"}),
                editor.patch(path, json={"revision": 1, "body": "Original plus draft"}),
            )
            assert sorted(r.status_code for r in attempts) == [200, 409]
            winner = next(r.json() for r in attempts if r.status_code == 200)
            loser = next(r.json() for r in attempts if r.status_code == 409)
            assert loser["error"]["code"] == "note_conflict"
            assert winner["revision"] == 2 and winner["tags"] == ["launch"]
            assert (await owner.get(path)).json() == winner

            # A stale caller who lost visibility cannot distinguish conflict from absence.
            hidden = await owner.patch(path, json={"revision": 2, "visibility": "private"})
            assert hidden.json()["revision"] == 3
            assert (await editor.patch(path, json={"revision": 2, "body": "stale"})).status_code == 404
            assert (await owner.delete(path, params={"revision": 3})).status_code == 204
            tid = (await owner.get("trash")).json()["items"][0]["id"]
            (await owner.post(f"trash/{tid}/restore")).raise_for_status()
            restored = (await owner.get(path)).json()
            assert restored["revision"] == 4 and restored["body"] == winner["body"]
            assert (await owner.patch(path, json={"revision": 3, "body": "old tab"})).status_code == 409

    asyncio.run(scenario())


def test_removed_editor_cannot_save_with_an_old_session_identity(workspace):
    _, gid, _ = workspace
    members = {member["username"]: member["id"] for member in groups.list_members(gid)}
    note = notes.create_note(gid, members["owner"], title="Plan", body="Keep", tags=[], visibility="shared")
    groups.soft_remove_member(gid, members["editor"], members["owner"])
    with pytest.raises(web.ApiError) as error:
        notes.update_note(gid, note["id"], actor_id=members["editor"], revision=1, body="stale")
    assert error.value.status == 404
    assert notes.get_note(gid, note["id"])["body"] == "Keep"


def test_long_prompt_and_stale_draft(as_member, monkeypatch):
    sent = []

    def capture(request):
        envelope = json.loads(request.content)
        task = StructuredLLMTask.from_payload(envelope["payload"])
        sent.append((task.user_input, len(request.content)))
        return httpx.Response(200, json={
            "backend_id": envelope["allowed_backends"][0], "output": {"action_items": ["Review plan"]},
        })

    async def scenario():
        async with as_member("owner") as client, as_member("owner") as other_tab:
            (await client.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
            (await client.put("me/ai-consent", json={"scope": "ai_assistant", "granted": True})).raise_for_status()
            note = (await client.post("notes", json={"title": "Launch", "body": "🐦" * 6000})).json()
            path = "notes/" + note["id"]
            actions = path + "/assistant/actions/"
            preview = (await client.post(actions + "preview")).json()
            assert preview["revision"] == 1 and preview["prompt_warning"] is None
            assert len(preview["preview_text"]) == 6021
            assert not sent
            request = approve(preview)
            draft = await client.post(actions + "execute", json=request)
            assert draft.status_code == 200 and sent[0][0] == preview["preview_text"]
            assert (await client.get(path)).json() == note
            too_long = {"revision": 1, "body": note["body"] + "Review plan"}
            assert (await client.patch(path, json=too_long)).status_code == 422
            assert (await client.get(path)).json() == note

            # An edited prompt can grow after replacement or JSON escaping.
            for prompt in ("Tia " * 1500, "\x01" * 8001):
                rejected = await client.post(actions + "execute", json={**request, "prompt_text": prompt})
                assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "prompt_too_large"
            assert len(sent) == 1
            revised = await client.post(actions + "preview", json={"revision": 1, "prompt_text": "🐦" * MAX_PROMPT_CHARS})
            boundary = await client.post(actions + "execute", json=approve(revised.json()))
            assert boundary.status_code == 200
            assert sent[-1][1] <= AISettings(secrets=("synthetic",)).max_body_bytes

            (await other_tab.patch(path, json={"revision": 1, "body": "Newer text"})).raise_for_status()
            assert (await client.post(actions + "execute", json=request)).status_code == 409
            assert len(sent) == 2
            assert (await client.patch(path, json={"revision": 1, "body": "Stale draft"})).status_code == 409
            assert (await client.get(path)).json()["body"] == "Newer text"
            merged = "  Newer text and draft\n"
            corrected = await client.patch(path, json={"revision": 2, "body": merged})
            assert corrected.json()["revision"] == 3 and corrected.json()["body"] == merged

            expanded = await client.patch(path, json={"revision": 3, "title": "L" * 160, "body": "Tia " * 1500})
            assert expanded.status_code == 200
            warning = (await client.post(actions + "preview")).json()
            assert warning["prompt_warning"] and len(warning["preview_text"]) > MAX_PROMPT_CHARS
            assert warning["preview_ref"] is None
            assert (await client.post(actions + "execute", json={})).status_code == 422
            assert len(sent) == 2

    with httpx.Client(transport=httpx.MockTransport(capture)) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())


def test_prompt_budget_matches_adapter_and_counts_escaped_bytes():
    assert MAX_PROMPT_CHARS == MAX_USER_INPUT_CHARS
    for prompt in ("🐦" * MAX_PROMPT_CHARS, "\x01" * (MAX_PROMPT_BYTES // 6)):
        assert scrub_override_prompt({"scrubbed_prompt": prompt}) == {"scrubbed_prompt": prompt}
        assert isinstance(scrub_override_prompt({"scrubbed_prompt": prompt + "x"}), Veto)


def test_delete_requires_last_seen_revision_and_preserves_newer_edit(as_member):
    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            note = (await owner.post("notes", json={"title": "Plan", "visibility": "shared"})).json()
            path = "notes/" + note["id"]
            latest = (await editor.patch(path, json={"revision": 1, "body": "Keep this change"})).json()
            for params in ({}, {"revision": 0}, {"revision": "bad"}):
                assert (await owner.delete(path, params=params)).status_code == 422
            stale = {"revision": note["revision"]}
            assert (await editor.delete(path, params=stale)).status_code == 403
            conflict = await owner.delete(path, params=stale)
            assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "note_conflict"
            assert (await owner.get(path)).json() == latest
            assert not (await owner.get("trash")).json()["items"]

            assert (await owner.delete(path, params={"revision": latest["revision"]})).status_code == 204
            item, = (await owner.get("trash")).json()["items"]
            (await owner.post(f"trash/{item['id']}/restore")).raise_for_status()
            restored = (await owner.get(path)).json()
            assert restored["body"] == latest["body"] and restored["revision"] == 3
            assert (await owner.delete(path, params={"revision": 2})).status_code == 409
            for blank in ("  ", " a ", "\t\n "):
                assert (await owner.get("search", params={"q": blank})).status_code == 422

    asyncio.run(scenario())
