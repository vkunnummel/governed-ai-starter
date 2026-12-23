"""Exercise historical consent checks under RLS with a recording mock transport."""

import asyncio
import json
from uuid import UUID

import pytest
from governed_core import db, web
from governed_core.ai import consents
from governed_core.groups import db as groups
from preview_helpers import approve, unissued
from starter.notes import db as notes


async def _grant(client, granted=True):
    (await client.put("me/ai-consent", json={"scope": "ai_assistant", "granted": granted})).raise_for_status()


async def _enable(owner):
    (await owner.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
    await _grant(owner)


async def _create(client, visibility):
    response = await client.post("notes", json={"title": "Plan", "body": "Schedule review", "visibility": visibility})
    response.raise_for_status()
    assert "consent_history" not in response.json()
    return "notes/" + response.json()["id"]


async def _preview(client, path):
    return await client.post(path + "/assistant/actions/preview")


async def _execute(client, path):
    preview = await _preview(client, path)
    preview.raise_for_status()
    return await client.post(path + "/assistant/actions/execute", json=approve(preview.json()))


async def _denied(client, path, sent, code="consent_review_required"):
    before = len(sent)
    revision = (await client.get(path)).json()["revision"]
    execute = await client.post(path + "/assistant/actions/execute", json=unissued(revision))
    for response in (await _preview(client, path), execute):
        assert response.status_code == 403 and response.json()["error"]["code"] == code
        assert "Casey" not in response.text and "editor" not in response.text
    assert len(sent) == before


def _purge(gid, member):
    with db.connect(gid) as c:
        c.execute("UPDATE members SET removed_at = now() - interval '32 days' WHERE id = %s", (member,))
    assert groups.purge_removed_members(gid) == 1


@pytest.mark.parametrize("visibility", ["shared", "restricted"])
def test_departure_affects_prior_notes_only(workspace, as_member, sent, visibility):
    _, gid, _ = workspace
    editor_id = next(m["id"] for m in groups.list_members(gid) if m["role"] == "editor")

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            await _enable(owner)
            old = await _create(owner, visibility)
            await _denied(owner, old, sent, "ai_not_allowed")
            await _grant(editor)
            (await _preview(owner, old)).raise_for_status()
            await _grant(editor, False)
            await _denied(owner, old, sent, "ai_not_allowed")
            await _grant(editor)
            (await _execute(owner, old)).raise_for_status()
            assert len(sent) == 1

            (await owner.delete(f"members/{editor_id}")).raise_for_status()
            with pytest.raises(web.ApiError):
                consents.set_consent(gid, editor_id, scope="ai_assistant", granted=True, allow_non_regional=False)
            await _denied(owner, old, sent)
            fresh = await _create(owner, visibility)
            assert (await _preview(owner, fresh)).json()["effective_sensitivity"] == visibility
            (await _execute(owner, fresh)).raise_for_status()
            assert len(sent) == 2

            # Neither a visibility change nor physical removal erases prior subjects.
            (await owner.patch(old, json={"revision": 1, "visibility": "private"})).raise_for_status()
            _purge(gid, editor_id)
            await _denied(owner, old, sent)
            (await _execute(owner, fresh)).raise_for_status()
            (await _execute(owner, await _create(owner, visibility))).raise_for_status()
            assert len(sent) == 4
            assert str(editor_id) not in json.dumps(sent)

    asyncio.run(scenario())


def test_transfer_and_trash_keep_history_until_reinstatement_and_fresh_consent(workspace, as_member, sent):
    _, gid, _ = workspace
    ids = {m["role"]: str(m["id"]) for m in groups.list_members(gid)}

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            await _enable(owner)
            await _grant(editor)
            path = await _create(editor, "restricted")
            member = "members/" + ids["editor"]
            (await owner.delete(member)).raise_for_status()
            (await owner.post(member + "/reassign-notes", json={"recipient_id": ids["owner"]})).raise_for_status()
            await _denied(owner, path, sent)
            (await owner.delete(path, params={"revision": 2})).raise_for_status()
            item = (await owner.get("trash")).json()["items"][0]
            (await owner.post("trash/" + item["id"] + "/restore")).raise_for_status()
            await _denied(owner, path, sent)
            (await owner.post(member + "/restore")).raise_for_status()
            await _denied(owner, path, sent, "ai_not_allowed")
            async with as_member("editor") as restored:
                await _grant(restored)
                (await owner.patch(path, json={"revision": 3, "visibility": "private"})).raise_for_status()
                assert (await _preview(restored, path)).status_code == 404
                assert (await _execute(owner, path)).json()["effective_sensitivity"] == "restricted"
                assert len(sent) == 1

    asyncio.run(scenario())


def test_reader_becomes_a_subject_on_save_and_managed_reader_enforces_floor(workspace, as_member, sent):
    _, gid, password = workspace
    owner_id = next(m["id"] for m in groups.list_members(gid) if m["role"] == "owner")

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            await _enable(owner)
            await _grant(editor)
            path = await _create(owner, "shared")
            for name, role in (("late", "editor"), ("reader", "managed")):
                groups.add_member(
                    gid, username=name, display_name=name, role_name=role, passphrase=password, actor_id=owner_id,
                )
            async with as_member("late") as late, as_member("reader") as reader:
                assert (await _preview(reader, path)).status_code == 403
                assert (await _preview(late, path)).status_code == 403
                assert (await _preview(owner, path)).json()["effective_sensitivity"] == "restricted"
                (await late.patch(path, json={"revision": 1, "body": "New details"})).raise_for_status()
                await _denied(owner, path, sent, "ai_not_allowed")
                await _grant(late)
                (await owner.patch(path, json={"revision": 2, "visibility": "private"})).raise_for_status()
                assert (await _execute(owner, path)).json()["effective_sensitivity"] == "restricted"
                assert len(sent) == 1
                await _grant(late, False)
                await _denied(owner, path, sent, "ai_not_allowed")

    asyncio.run(scenario())


def test_unknown_history_survives_edits_and_cannot_be_forged(workspace, as_member, sent):
    _, gid, _ = workspace

    async def scenario():
        async with as_member("owner") as owner:
            await _enable(owner)
            path = await _create(owner, "private")
            nid = UUID(path.split("/")[-1])
            with db.connect(gid) as c:
                c.execute("UPDATE notes SET consent_history = NULL WHERE id = %s", (nid,))
            await _denied(owner, path, sent)
            assert (await owner.patch(path, json={"revision": 1, "consent_history": {}})).status_code == 422
            (await owner.patch(path, json={"revision": 1, "body": "Updated"})).raise_for_status()
            assert notes.get_note(gid, nid)["body"] == "Updated"
            await _denied(owner, path, sent)

    asyncio.run(scenario())
