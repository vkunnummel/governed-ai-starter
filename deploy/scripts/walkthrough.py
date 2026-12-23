"""Verify the synthetic Notes scenario through HTTP. Only the demo launcher selects the host."""

from __future__ import annotations

import io
import json
import secrets
import time
import zipfile
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

TITLE = "Launch checklist"
BODY = "Casey will review the Northstar release on Friday.\nSend feedback to person@example.org."
SCRUBBED = (
    "Title: Launch checklist\n\nBody:\n[MEMBER] will review the [WORKSPACE] release on Friday.\n"
    "Send feedback to person@example.org."
)


class Member:
    def __init__(self, base):
        self.api = base + "/api/v1/"
        self.client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def call(self, method, path, body=None, expected=200):
        headers = {"X-Requested-With": "governed-app", "Content-Type": "application/json"}
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.api + path, data=data, headers=headers, method=method)
        try:
            response = self.client.open(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise RuntimeError(f"{method} {path} returned {response.status}, expected {expected}")
            if expected == 204:
                return None
            if response.headers.get_content_type() == "application/zip":
                with zipfile.ZipFile(io.BytesIO(response.read())) as archive:
                    return json.loads(archive.read("data.json"))
            return json.load(response)

    def workspace(self, name, password):
        result = self.call("POST", "groups", {
            "group_name": name, "owner_username": "alex", "owner_display_name": "Alex", "passphrase": password,
        }, 201)
        self.call("PUT", "settings", {"switches": {"assistant_enabled": True}})
        self.consent(True)
        return result["group_id"]

    def consent(self, grant):
        self.call("PUT", "me/ai-consent", {"scope": "ai_assistant", "granted": grant})

    def export(self, password, scope):
        self.call("POST", "group/export?scope=" + scope, {"passphrase": password})
        return self.call("GET", "group/export/download")


def approval(preview):
    return {
        "preview_ref": preview["preview_ref"], "revision": preview["revision"], "approve_send": True,
        "preferred_backend_id": preview["preferred_backend_id"], "prompt_text": preview["preview_text"],
    }


def check_upgrade(base, legacy):
    member = Member(base)
    member.call("POST", "session", legacy["login"])
    grants = member.call("GET", "me/ai-consent")["consents"]
    assert not any(row["granted"] for row in grants)
    member.consent(True)
    trash, = member.call("GET", "trash")["items"]
    assert trash["label"] == "Archived plan"
    member.call("POST", f"trash/{trash['id']}/restore")
    for title, nid in legacy["ids"].items():
        note = member.call("GET", f"notes/{nid}")
        assert note["title"] == title and note["body"] == f"{title} · café 📌"
        assert note["revision"] == 1 and note["tags"] == ["legacy"]
        denied = member.call("POST", f"notes/{nid}/assistant/actions/preview", expected=403)
        assert denied["error"]["code"] == "consent_review_required"
        saved = member.call("PATCH", f"notes/{nid}", {"revision": 1, "body": "After upgrade"})
        assert saved["revision"] == 2
    print("Upgrade passed · original encrypted note and restored trash are readable and editable, AI stays blocked")


def run(base, count):
    if not __debug__:
        raise RuntimeError("Run without Python optimization so all demo checks execute")
    owner, editor, outside = (Member(base) for _ in range(3))
    password = secrets.token_urlsafe(16)
    gid = owner.workspace("Northstar", password)
    owner.call("POST", "members", {
        "username": "casey", "display_name": "Casey", "role": "editor", "passphrase": password,
    }, 201)
    editor.call("POST", "session", {"group_id": gid, "username": "casey", "passphrase": password})
    other_gid = outside.workspace("Harbor", password)
    note = owner.call("POST", "notes", {"title": TITLE, "body": BODY, "visibility": "shared"}, 201)
    path = "notes/" + note["id"]
    actions = path + "/assistant/actions/"
    for _ in range(40):
        if owner.call("GET", "me")["assistant_available"]:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("Development mock did not become ready")

    denied = owner.call("POST", actions + "preview", expected=403)
    assert denied["error"]["code"] == "ai_not_allowed" and count() == 0
    print("1  Missing consent    · denied · 0 mock calls")
    editor.consent(True)
    preview = owner.call("POST", actions + "preview")
    assert preview["preview_text"] == SCRUBBED and preview["preview_ref"]
    route, = preview["destinations"]
    assert route["id"] == preview["preferred_backend_id"] and route["label"].startswith("Development mock")
    assert count() == 0
    print("2  Preview            · 0 mock calls\n   " + route["label"])
    print("   " + SCRUBBED.replace("\n", "\n   "))
    editor.consent(False)
    denied = owner.call("POST", actions + "execute", approval(preview), 403)
    assert denied["error"]["code"] == "ai_not_allowed" and count() == 0
    print("3  Consent withdrawn  · denied · 0 mock calls")

    editor.consent(True)
    fresh = owner.call("POST", actions + "preview")
    assert fresh["preview_ref"] != preview["preview_ref"] and fresh["preview_text"] == SCRUBBED
    assert fresh["destinations"] == [route] and count() == 0
    draft = owner.call("POST", actions + "execute", approval(fresh))
    assert draft["backend_id"] == route["id"] and count() == 1
    assert owner.call("GET", path) == note
    print("4  Fresh approval     · 1 mock call · saved note still at revision 1")
    proposed = BODY + "\n\nAction items:\n" + "\n".join("- " + s for s in draft["draft"]["action_items"])
    patch = {"revision": 1, "body": proposed, "draft_request_id": draft["request_id"]}
    saved = owner.call("PATCH", path, patch)
    assert saved["revision"] == 2 and editor.call("GET", path)["body"] == proposed
    history = owner.export(password, "activity")["activity_log"]
    events = [r["event"] for r in history if r["request_id"] == draft["request_id"]]
    assert sorted(events) == ["ai_draft_generated", "ai_draft_saved", "ai_send_allowed"]
    print("5  Explicit save      · revision 2 · send, draft and save share one request ID")

    # Use a real trash ID and a valid approved request so a 404 tests visibility, not malformed input.
    spare = owner.call("POST", "notes", {"title": "Northstar archive", "visibility": "shared"}, 201)
    owner.call("DELETE", f"notes/{spare['id']}?revision={spare['revision']}", expected=204)
    item, = owner.call("GET", "trash")["items"]
    assert outside.call("GET", "notes")["notes"] == []
    assert outside.call("GET", "search?q=Launch")["results"]["notes"] == []
    outside.call("GET", path, expected=404)
    outside.call("PATCH", path, {"body": "Outside edit", "revision": 2}, 404)
    assert outside.call("GET", "trash")["items"] == []
    outside.call("POST", f"trash/{item['id']}/restore", expected=404)
    outside.call("POST", actions + "preview", expected=404)
    current = owner.call("POST", actions + "preview")
    outside.call("POST", actions + "execute", approval(current), 404)
    archive = outside.export(password, "workspace")
    assert archive["workspace"]["id"] == other_gid and archive["edition_data"]["notes"] == []
    assert not any(value in str(archive) for value in (gid, TITLE, BODY, note["id"], draft["request_id"]))
    assert owner.call("GET", path) == saved and count() == 1
    print("6  Other workspace    · isolated across notes, search, trash, AI and export · 1 mock call total")
    owner.call("POST", "notes", {"title": "Pilot launch", "body": BODY, "visibility": "shared"}, 201)
    editor.consent(False)
    return {"base": base, "group_id": gid, "other_id": other_gid, "passphrase": password}
