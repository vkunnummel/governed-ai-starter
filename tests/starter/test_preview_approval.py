"""One reviewed request can authorize at most one dispatch, including on failure."""

import asyncio
from uuid import uuid4

import httpx
from governed_core import db, rules
from governed_core.ai import consents, runtime
from governed_core.groups import db as groups
from preview_helpers import approve
from starter.assistant import approvals

GRANT = {"scope": "ai_assistant", "granted": True}


async def setup_note(owner, editor=None):
    (await owner.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
    (await owner.put("me/ai-consent", json=GRANT)).raise_for_status()
    if editor:
        (await editor.put("me/ai-consent", json=GRANT)).raise_for_status()
    note = (await owner.post("notes", json={
        "title": "Agenda", "body": "Casey at Demo", "visibility": "shared" if editor else "private",
    })).json()
    return f"notes/{note['id']}/assistant/actions/"


async def preview(owner, path, **changes):
    response = await owner.post(path + "preview", json=changes)
    response.raise_for_status()
    return response.json()


def test_explicit_approval_exact_text_and_concurrent_single_use(workspace, as_member, sent):
    _, gid, _ = workspace

    async def scenario():
        async with as_member("owner") as owner, as_member("owner") as other:
            path = await setup_note(owner)
            first = await preview(owner, path)
            assert "[MEMBER] at [WORKSPACE]" in first["preview_text"]
            edited = await preview(owner, path, revision=1, prompt_text="  Casey, email person@example.org 🐦 e\u0301  ")
            assert edited["preview_text"] == "[MEMBER], email person@example.org 🐦 é"
            request = approve(edited)
            with db.connect(gid) as c:
                rows = c.execute("SELECT * FROM ai_previews").fetchall()
                assert len(rows) == 2 and set(rows[0]) == {"binding_hash", "expires_at", "group_id"}
                assert request["preview_ref"] not in str(rows) and "example.org" not in str(rows)

            for field in request:
                incomplete = {k: v for k, v in request.items() if k != field}
                assert (await owner.post(path + "execute", json=incomplete)).status_code == 422
            for flag in (False, 1, "true"):
                assert (await owner.post(path + "execute", json={**request, "approve_send": flag})).status_code == 422
            for delta in (
                {"prompt_text": request["prompt_text"] + " "}, {"prompt_text": "Casey"},
                {"preview_ref": first["preview_ref"]}, {"preview_ref": str(uuid4())}, {"revision": 2},
            ):
                assert (await owner.post(path + "execute", json={**request, **delta})).status_code == 409
            assert not sent
            urls = [c.post(path + "execute", json=request) for c in (owner, other)]
            assert sorted(r.status_code for r in await asyncio.gather(*urls)) == [200, 409]
            assert (await owner.post(path + "execute", json=request)).status_code == 409
            assert len(sent) == 1
            payload = sent[0]["payload"]
            assert set(payload) == {"task_kind", "instruction", "user_input", "output_schema"}
            assert payload["user_input"] == request["prompt_text"]
            assert sent[0]["allowed_backends"] == [request["preferred_backend_id"]]
            assert (await owner.get(path.split("/assistant")[0])).json()["revision"] == 1

    asyncio.run(scenario())


def test_workspace_actor_note_expiry_and_cleanup(workspace, as_member, sent, monkeypatch):
    app, gid, password = workspace

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await setup_note(owner, editor)
            request = approve(await preview(owner, path))
            assert (await editor.post(path + "execute", json=request)).status_code == 409
            second = (await owner.post("notes", json={"title": "Agenda", "body": "Casey at Demo", "visibility": "shared"})).json()
            other_path = f"notes/{second['id']}/assistant/actions/"
            assert (await owner.post(other_path + "execute", json=request)).status_code == 409

            other_gid, _ = groups.create_group_with_owner(
                group_name="Demo", owner_username="owner", owner_display_name="Tia", passphrase=password,
            )
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://localhost/api/v1/",
                    headers={"X-Requested-With": "governed-app"},
                ) as other:
                    (await other.post("session", json={
                        "group_id": str(other_gid), "username": "owner", "passphrase": password,
                    })).raise_for_status()
                    other_path = await setup_note(other)
                    with db.connect(other_gid) as c:
                        assert not c.execute("SELECT * FROM ai_previews").fetchall()
                    assert (await other.post(path + "execute", json=request)).status_code == 404
                    assert (await other.post(other_path + "execute", json=request)).status_code == 409
            finally:
                groups.delete_group(other_gid)
            monkeypatch.setattr(approvals, "PREVIEW_TTL_SECONDS", -1)
            expired = approve(await preview(owner, path))
            assert (await owner.post(path + "execute", json=expired)).status_code == 409
            with db.connect(gid) as c:
                approvals.purge_expired(gid, c)
                assert len(c.execute("SELECT * FROM ai_previews").fetchall()) == 1
            (await owner.patch(path.split("/assistant")[0], json={"revision": 1, "body": "Changed"})).raise_for_status()
            assert (await owner.post(path + "execute", json=request)).status_code == 409
            assert not sent

    asyncio.run(scenario())


def test_consent_renewal_switch_and_policy_changes(as_member, monkeypatch, sent):
    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await setup_note(owner, editor)
            request = approve(await preview(owner, path))
            (await editor.put("me/ai-consent", json={**GRANT, "granted": False})).raise_for_status()
            assert (await owner.post(path + "execute", json=request)).status_code == 403
            (await editor.put("me/ai-consent", json=GRANT)).raise_for_status()
            assert (await owner.post(path + "execute", json=request)).status_code == 409
            request = approve(await preview(owner, path))
            for enabled, expected in ((False, 403), (True, 409)):
                (await owner.put("settings", json={"switches": {"assistant_enabled": enabled}})).raise_for_status()
                assert (await owner.post(path + "execute", json=request)).status_code == expected
            request = approve(await preview(owner, path))
            monkeypatch.setattr(consents, "POLICY_VERSION", "next")
            assert (await owner.post(path + "execute", json=request)).status_code == 403
            for client in (owner, editor):
                rows = (await client.get("me/ai-consent")).json()["consents"]
                assert all(not row["granted"] and row["policy_version"] == "next" for row in rows)
                assert (await client.put("me/ai-consent", json={**GRANT, "policy_version": "next"})).status_code == 422
                (await client.put("me/ai-consent", json=GRANT)).raise_for_status()
            assert (await owner.post(path + "execute", json=request)).status_code == 409
            assert not sent
            renewed = approve(await preview(owner, path))
            (await owner.post(path + "execute", json=renewed)).raise_for_status()
            assert len(sent) == 1

    asyncio.run(scenario())


def test_timeout_does_not_restore_consumed_reference(workspace, as_member, monkeypatch):
    attempts = []

    def fail(request):
        attempts.append(request)
        raise httpx.ReadTimeout("synthetic timeout")

    async def scenario():
        async with as_member("owner") as owner:
            path = await setup_note(owner)
            body = approve(await preview(owner, path))
            assert (await owner.post(path + "execute", json=body)).status_code == 503
            assert (await owner.post(path + "execute", json=body)).status_code == 409
            assert len(attempts) == 1
            with db.connect(workspace[1]) as c:
                rows = c.execute(
                    "SELECT event, reason, request_id FROM activity_log ORDER BY created_at",
                ).fetchall()
            failure = next(row for row in rows if row["event"] == "ai_execution_failed")
            assert failure["reason"] == "assistant_unavailable"
            assert [r["event"] for r in rows if r["request_id"] == failure["request_id"]] == [
                "ai_send_allowed", "ai_execution_failed",
            ]
            assert not any(row["event"] == "ai_draft_generated" for row in rows)

    with httpx.Client(transport=httpx.MockTransport(fail)) as mock:
        monkeypatch.setattr(runtime, "_shared_http_client", mock)
        asyncio.run(scenario())


def test_legacy_client_version_cannot_authorize_sending(workspace, as_member, sent):
    _, gid, _ = workspace

    async def scenario():
        async with as_member("owner") as owner:
            path = await setup_note(owner)
            with db.connect(gid) as c:
                c.execute("UPDATE ai_consents SET server_issued = false WHERE group_id = %s", (gid,))
            rows = (await owner.get("me/ai-consent")).json()["consents"]
            assert all(not row["granted"] for row in rows)
            assert (await owner.post(path + "preview")).status_code == 403
            assert not sent
            (await owner.put("me/ai-consent", json=GRANT)).raise_for_status()
            assert (await preview(owner, path))["preview_ref"]

    asyncio.run(scenario())


def test_denials_count_once_per_member_without_spending_workspace_quota(workspace, as_member, monkeypatch, sent):
    _, gid, _ = workspace
    monkeypatch.setattr(rules, "AI_PREVIEWS_PER_MINUTE", 2)
    monkeypatch.setattr(rules, "AI_REQUESTS_PER_HOUR", 2)
    monkeypatch.setattr(rules, "AI_REQUESTS_PER_HOUR_PER_GROUP", 1)

    async def scenario():
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await setup_note(owner, editor)
            (await editor.put("me/ai-consent", json={**GRANT, "granted": False})).raise_for_status()
            assert (await owner.post(path + "preview")).status_code == 403
            (await editor.put("me/ai-consent", json=GRANT)).raise_for_status()
            reviewed = approve(await preview(owner, path))
            with db.connect(gid) as c:
                before_429 = c.execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"]
            for _ in range(3):
                limited = await owner.post(path + "preview")
                assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
            with db.connect(gid) as c:
                assert c.execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"] == before_429

            stale = {**reviewed, "preview_ref": str(uuid4())}
            assert (await owner.post(path + "execute", json=stale)).status_code == 409
            assert not sent
            (await owner.post(path + "execute", json=reviewed)).raise_for_status()
            with db.connect(gid) as c:
                before_exec_429 = c.execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"]
            for _ in range(3):
                limited = await owner.post(path + "execute", json=reviewed)
                assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
            with db.connect(gid) as c:
                assert c.execute("SELECT COUNT(*) AS n FROM activity_log").fetchone()["n"] == before_exec_429
            # The editor has independent preview capacity, but the one workspace dispatch was used.
            other = approve(await preview(editor, path))
            assert (await editor.post(path + "execute", json=other)).status_code == 429
            assert len(sent) == 1

    asyncio.run(scenario())
