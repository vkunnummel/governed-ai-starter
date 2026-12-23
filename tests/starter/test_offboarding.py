"""Exercise membership recovery, note ownership and trash under real tenant RLS."""

import asyncio
from uuid import UUID, uuid4

import pytest
from governed_core import db, web
from governed_core.groups import db as groups
from psycopg.errors import ForeignKeyViolation
from starter.notes import db as notes


def _members(gid):
    return {m["username"]: m["id"] for m in groups.list_members(gid, include_removed=True)}


def _set_age(gid, mid, days):
    with db.connect(gid) as c:
        c.execute(
            """UPDATE members SET removed_at = statement_timestamp() - make_interval(days => %s)
               WHERE group_id = %s AND id = %s AND removed_at IS NOT NULL""",
            (days, gid, mid),
        )


def _create(gid, author, visibility):
    return notes.create_note(
        gid, author, title="Title " + visibility, body="Body " + visibility, tags=["work"], visibility=visibility,
    )["id"]


def test_calendar_month_clamps_to_february(starter_db):
    with starter_db.connect() as c:
        row = c.execute(
            """SELECT '2024-01-31 13:15+00'::timestamptz + %s::interval AS leap,
                      '2025-01-31 13:15+00'::timestamptz + %s::interval AS ordinary""",
            (groups.member_recovery_interval(), groups.member_recovery_interval()),
        ).fetchone()
        assert row["leap"].isoformat() == "2024-02-29T13:15:00+00:00"
        assert row["ordinary"].isoformat() == "2025-02-28T13:15:00+00:00"


def test_access_ends_immediately_and_recovery_requires_new_session_and_consent(workspace, as_member):
    _, gid, password = workspace
    member = _members(gid)["editor"]
    private = _create(gid, member, "private")

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            (await editor.put("me/ai-consent", json={"scope": "ai_assistant", "granted": True})).raise_for_status()
            (await editor.post("group/export", json={"passphrase": password})).raise_for_status()
            assert (await owner.delete(f"members/{member}")).status_code == 204
            assert (await editor.get("me")).status_code == 401
            assert (await owner.get(f"notes/{private}")).status_code == 404
            with db.connect(gid) as c:
                for table in ("sessions", "export_tokens", "ai_consents"):
                    assert not c.execute(
                        f"SELECT 1 FROM {table} WHERE group_id = %s AND member_id = %s", (gid, member)
                    ).fetchone()
            _set_age(gid, member, 8)
            assert groups.purge_removed_members(gid) == 0
            pending = (await owner.get("members/removed")).json()["members"]
            assert pending[0]["recoverable"] and pending[0]["team_notes"] == 0
            (await owner.post(f"members/{member}/restore")).raise_for_status()
            assert (await editor.get("me")).status_code == 401
            async with as_member("editor") as restored:
                assert (await restored.get(f"notes/{private}")).json()["body"] == "Body private"
                consents = (await restored.get("me/ai-consent")).json()["consents"]
                assert not any(c["granted"] for c in consents)

    asyncio.run(scenario())


def test_expiry_erases_only_private_notes_and_waits_for_an_eligible_recipient(workspace, as_member):
    _, gid, password = workspace
    roster = _members(gid)
    author, owner = roster["editor"], roster["owner"]
    managed = groups.add_member(
        gid, username="reader", display_name="Reader", role_name="managed", passphrase=password, actor_id=owner,
    )
    successor = groups.add_member(
        gid, username="next", display_name="Next", role_name="editor", passphrase=password, actor_id=owner,
    )
    private, shared, restricted = [_create(gid, author, v) for v in ("private", "shared", "restricted")]
    unrelated = _create(gid, owner, "private")
    assert groups.soft_remove_member(gid, author, owner)
    _set_age(gid, author, 32)
    assert not groups.restore_member(gid, author, owner)
    with pytest.raises(ForeignKeyViolation), db.connect(gid) as c:
        c.execute("DELETE FROM members WHERE group_id = %s AND id = %s", (gid, author))

    # A missing recipient defers only the member row, never expiry of the private content.
    assert groups.purge_removed_members(gid) == 0
    assert notes.get_note(gid, private) is None
    assert notes.get_note(gid, unrelated)["body"] == "Body private"
    assert notes.get_note(gid, shared)["owner_id"] == author
    with pytest.raises(web.ApiError) as err:
        notes.update_note(gid, shared, actor_id=owner, revision=1, visibility="private")
    assert err.value.status == 403
    assert not notes.delete_note_to_trash(gid, shared, author, revision=1)

    async def scenario():
        path = f"members/{author}/reassign-notes"
        async with as_member("owner") as admin, as_member("next") as editor:
            pending = (await admin.get("members/removed")).json()["members"][0]
            assert not pending["recoverable"] and pending["needs_reassignment"] and pending["team_notes"] == 2
            assert (await editor.get("members/removed")).status_code == 403
            target = {"recipient_id": str(successor["id"])}
            assert (await editor.post(path, json=target)).status_code == 403
            for invalid in (managed["id"], author, uuid4()):
                assert (await admin.post(path, json={"recipient_id": str(invalid)})).status_code == 422
            assert (await admin.post(path, json=target)).json() == {"reassigned": 2}
            assert (await admin.post(path, json=target)).json() == {"reassigned": 0}
            assert groups.purge_removed_members(gid) == 1
            assert "editor" not in _members(gid)
            for nid, vis in ((shared, "shared"), (restricted, "restricted")):
                note = notes.get_note(gid, nid)
                assert note["owner_id"] == successor["id"] and note["revision"] == 2
                assert note["visibility"] == vis and note["body"] == "Body " + vis
            assert (await editor.patch(f"notes/{shared}", json={"revision": 1, "body": "old"})).status_code == 409
            (await admin.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
            denied = await editor.post(f"notes/{shared}/assistant/actions/preview")
            assert denied.status_code == 403 and denied.json()["error"]["code"] == "consent_review_required"
            async with as_member("reader") as reader:
                assert (await reader.get(f"notes/{shared}")).status_code == 200
                assert (await reader.get(f"notes/{restricted}")).status_code == 404
                assert (await reader.get("trash")).status_code == 403

    asyncio.run(scenario())


def test_restore_preserves_early_transfers_and_recovers_private_notes(workspace, as_member):
    _, gid, _ = workspace
    roster = _members(gid)
    author, owner = roster["editor"], roster["owner"]
    private = _create(gid, author, "private")
    shared = _create(gid, author, "shared")
    assert groups.soft_remove_member(gid, author, owner)
    _set_age(gid, author, 27)

    async def scenario():
        async with as_member("owner") as admin:
            response = await admin.post(f"members/{author}/reassign-notes", json={"recipient_id": str(owner)})
            assert response.json() == {"reassigned": 1}
            assert (await admin.get(f"notes/{private}")).status_code == 404
            (await admin.post(f"members/{author}/restore")).raise_for_status()
            assert (await admin.get("members/removed")).json()["members"] == []
            assert groups.purge_removed_members(gid) == 0
        async with as_member("editor") as restored:
            assert (await restored.get(f"notes/{shared}")).json()["owner_id"] == str(owner)
            assert (await restored.get(f"notes/{private}")).json()["owner_id"] == str(author)

    asyncio.run(scenario())


def test_private_only_member_is_purged_without_trash_or_recovery(workspace):
    _, gid, _ = workspace
    roster = _members(gid)
    author, owner = roster["editor"], roster["owner"]
    private = _create(gid, author, "private")
    groups.soft_remove_member(gid, author, owner)
    _set_age(gid, author, 32)
    assert groups.purge_removed_members(gid) == 1
    assert groups.purge_removed_members(gid) == 0
    assert not groups.restore_member(gid, author, owner)
    assert notes.get_note(gid, private) is None
    with db.connect(gid) as c:
        assert not c.execute("SELECT id FROM trash WHERE group_id = %s", (gid,)).fetchall()


@pytest.mark.parametrize("legacy", [False, True])
def test_private_trash_is_author_only_even_with_a_legacy_label(workspace, as_member, legacy):
    _, gid, _ = workspace
    author = _members(gid)["editor"]
    private = _create(gid, author, "private")

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            assert (await editor.delete(f"notes/{private}", params={"revision": 1})).status_code == 204
            item = (await editor.get("trash")).json()["items"][0]
            assert item["label"] == "Private note"
            tid = UUID(item["id"])
            if legacy:
                # Reproduce the original encrypted title label without changing the snapshot.
                with db.connect(gid) as c:
                    c.execute("UPDATE trash SET label = %s WHERE id = %s", (
                        db.seal("trash", "label", "Title private", gid, tid), tid,
                    ))
            assert (await owner.get("trash")).json()["items"] == []
            assert (await owner.post(f"trash/{tid}/restore")).status_code == 404
            (await editor.post(f"trash/{tid}/restore")).raise_for_status()
            assert (await owner.get(f"notes/{private}")).status_code == 404
            note = (await editor.get(f"notes/{private}")).json()
            assert note["visibility"] == "private" and note["title"] == "Title private"
            assert note["owner_id"] == str(author) and note["body"] == "Body private"

    asyncio.run(scenario())


def test_disclosed_consent_retention_matches_withdrawal_and_removal(workspace, as_member):
    _, gid, _ = workspace
    member = _members(gid)["editor"]

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            privacy = (await owner.get("privacy")).json()["tables"]
            notice = next(row["retention"] for row in privacy if row["name"] == "ai_consents")
            assert "including a withdrawal" in notice and "member removal" in notice
            assert "activity_log" in notice and "regional retention" in notice
            for granted in (True, False):
                (await editor.put("me/ai-consent", json={"scope": "ai_assistant", "granted": granted})).raise_for_status()
                with db.connect(gid) as c:
                    row, = c.execute("SELECT granted FROM ai_consents WHERE member_id = %s", (member,)).fetchall()
                    assert row["granted"] is granted
            (await owner.delete(f"members/{member}")).raise_for_status()
            with db.connect(gid) as c:
                assert not c.execute("SELECT 1 FROM ai_consents WHERE member_id = %s", (member,)).fetchone()
                events = c.execute(
                    "SELECT enabled FROM activity_log WHERE actor_id = %s AND event = 'ai_consent_updated' ORDER BY created_at",
                    (member,),
                ).fetchall()
                assert [e["enabled"] for e in events] == [True, False]

    asyncio.run(scenario())
