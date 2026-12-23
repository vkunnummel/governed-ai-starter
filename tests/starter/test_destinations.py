"""Route real signed starter requests through the AI service to recording adapters."""

import asyncio
import json
import os
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from governed_core.ai import readiness, runtime
from governed_core.ai.destinations import MOCK, destinations
from preview_helpers import approve, unissued
from server.adapters import RegionalOpenAIAdapter
from server.destinations import destinations as ai_destinations
from server.main import create_app
from server.settings import Settings, SettingsError

APPROVAL = "strict_default|team-a|https://region.example.org:443/v1/chat/completions|model-1"
REGIONAL = {
    "AI_EGRESS_PROXY_URL": "http://ai-proxy:8080",
    "AI_UPSTREAM_HOST": "region.example.org",
    "AI_ALLOWED_UPSTREAM_HOSTS": "region.example.org",
    "AI_REGIONAL_MODEL": "model-1",
    "AI_REGIONAL_DEPLOYMENT": "team-a",
    "AI_REGIONAL_APPROVAL": APPROVAL,
}


@pytest.mark.parametrize("key,value", [
    ("AI_REGIONAL_APPROVAL", ""), ("AI_REGION", "eu_example"), ("AI_REGIONAL_DEPLOYMENT", "other"),
    ("AI_REGIONAL_MODEL", "model-2"), ("AI_UPSTREAM_HOST", "elsewhere.example.org"),
    ("AI_EGRESS_PROXY_URL", "https://region.example.org"), ("AI_ALLOWED_UPSTREAM_HOSTS", "other.example.org"),
])
def test_unapproved_regional_config_refused_before_startup(key, value):
    env = {**REGIONAL, "AI_SHARED_SECRET": "test-key-for-routing-only", key: value}
    with pytest.raises(SettingsError):
        Settings.from_env(env)
    with pytest.raises(ValueError):
        destinations(env, env.get("AI_REGION", "strict_default"))


def test_core_and_ai_service_destinations_stay_in_parity():
    valid_envs = (
        {},
        {"AI_EGRESS_PROXY_URL": MOCK},
        {
            "AI_LOCAL_SERVER_URL": "http://vllm.internal:8000/",
            "AI_LOCAL_BACKEND_ID": "local_custom",
            "AI_LOCAL_MODEL": "org/local-7b:q4",
            "AI_LOCAL_QUALITY": "baseline",
            "AI_EGRESS_PROXY_URL": MOCK,
            "AI_REGIONAL_BACKEND_ID": "regional_custom",
            "AI_REGIONAL_MODEL": "mock-model-1",
            "AI_NON_REGIONAL_PROXY_URL": "https://global-proxy.internal:8443",
            "AI_NON_REGIONAL_BACKEND_ID": "global_custom",
            "AI_NON_REGIONAL_MODEL": "frontier-2.5",
        },
        {
            **REGIONAL,
            "AI_LOCAL_SERVER_URL": MOCK,
            "AI_LOCAL_QUALITY": "standard",
            "AI_NON_REGIONAL_PROXY_URL": "https://global-proxy.internal:8443/",
        },
    )
    for env in valid_envs:
        core_routes = destinations(env, "strict_default")
        svc_routes = ai_destinations(env, "strict_default")
        assert [(r.id, r.kind, r.region, r.url, r.model, r.quality, r.approval, r.fingerprint) for r in core_routes] == [
            (r.id, r.kind, r.region, r.url, r.model, r.quality, r.approval, r.fingerprint) for r in svc_routes
        ]
        assert [replace(r.spec("restricted", available=bool(r.url)), label="") for r in core_routes] == [
            r.spec("restricted", available=bool(r.url)) for r in svc_routes
        ]


@pytest.mark.parametrize("env", [
    {"AI_LOCAL_BACKEND_ID": "bad-id"},
    {"AI_LOCAL_BACKEND_ID": "same_id", "AI_REGIONAL_BACKEND_ID": "same_id"},
    {"AI_LOCAL_SERVER_URL": "http://ai-proxy:8080"},
    {"AI_NON_REGIONAL_PROXY_URL": "http://ai-proxy:8080"},
    {"AI_LOCAL_SERVER_URL": "http://user:pass@local.internal:8000"},
    {"AI_LOCAL_SERVER_URL": "http://local.internal:8000?a=1"},
    {"AI_LOCAL_SERVER_URL": "http://local.internal:8000#frag"},
    {"AI_NON_REGIONAL_PROXY_URL": "ftp://global.internal:21"},
    {"AI_LOCAL_MODEL": "bad model"},
    {"AI_REGIONAL_MODEL": ""},
    {"AI_LOCAL_QUALITY": "ultra"},
    {**REGIONAL, "AI_REGIONAL_APPROVAL": "wrong"},
    {**REGIONAL, "AI_REGIONAL_DEPLOYMENT": "bad/deploy"},
    {**REGIONAL, "AI_UPSTREAM_HOST": "evil.example.org"},
    {**REGIONAL, "AI_EGRESS_PROXY_URL": "http://other-proxy:8080"},
])
def test_core_and_ai_service_reject_same_invalid_destinations(env):
    with pytest.raises(ValueError):
        destinations(env, "strict_default")
    with pytest.raises(ValueError):
        ai_destinations(env, "strict_default")


async def _actions(owner, editor):
    (await owner.put("settings", json={"switches": {"assistant_enabled": True}})).raise_for_status()
    for client in (owner, editor):
        (await client.put("me/ai-consent", json={"scope": "ai_assistant", "granted": True})).raise_for_status()
    res = await owner.post("notes", json={"title": "Plan", "body": "Schedule review", "visibility": "restricted"})
    return "notes/" + res.json()["id"] + "/assistant/actions/"


async def _refresh(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        await readiness.refresh(client, "http://mock.invalid")


def _service(monkeypatch, options, upstream):
    for key, value in options.items():
        monkeypatch.setenv(key, value)
    cfg = Settings.from_env({**os.environ, "AI_ALLOWED_HOSTS": "mock.invalid"})
    adapters = {
        r.id: RegionalOpenAIAdapter(
            r.url, model=r.model, approval=r.approval, timeout_seconds=2, max_tokens=256,
            temperature=0, http_client=upstream,
        )
        for r in cfg.routes if r.url
    }
    return create_app(cfg, adapters=adapters)


@pytest.fixture
def upstream():
    writes = []
    headers = {"X-Governed-Route": APPROVAL}

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/health" and not request.content
            return httpx.Response(200, headers=headers)
        writes.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"action_items": ["Plan"]})}}],
        })

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        yield client, writes, headers


@pytest.mark.parametrize("tier,cloud", [("baseline", False), ("standard", False), ("standard", True)])
def test_local_quality_and_no_fallback(as_member, monkeypatch, upstream, tier, cloud):
    client, writes, _ = upstream
    ai = _service(monkeypatch, {
        "AI_LOCAL_SERVER_ENABLED": "1", "AI_LOCAL_SERVER_URL": MOCK, "AI_LOCAL_MODEL": "local-test",
        "AI_LOCAL_QUALITY": tier, "AI_LOCAL_BACKEND_ID": "local_demo", "AI_EGRESS_PROXY_URL": MOCK if cloud else "",
    }, client)

    async def scenario():
        await _refresh(ai)
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await _actions(owner, editor)
            preview = await owner.post(path + "preview")
            assert not writes
            if tier == "baseline":
                assert preview.json()["allowed_backends"] == ["local_demo"]
                assert "mock" in preview.json()["destinations"][0]["label"]
            elif cloud:
                assert preview.json()["allowed_backends"] == ["regional_strict_default"]
                assert "baseline" in preview.json()["routing_warning"]
            else:
                assert preview.status_code == 503 and "baseline" in preview.text

            request = approve(preview.json()) if preview.is_success else unissued()
            local = await owner.post(path + "execute", json={**request, "preferred_backend_id": "local_demo"})
            if tier == "baseline":
                assert local.json()["backend_id"] == "local_demo"
                assert len(writes) == 1 and json.loads(writes[0].content)["model"] == "local-test"
            else:
                assert local.status_code == 503 and not writes
            if cloud:
                (await owner.post(path + "execute", json=approve(preview.json()))).raise_for_status()
                assert len(writes) == 1 and json.loads(writes[0].content)["model"] == "demo-model"

    with TestClient(ai) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())


def test_regional_proxy_drift_rejects_before_sending_text(as_member, monkeypatch, upstream):
    client, writes, headers = upstream
    ai = _service(monkeypatch, REGIONAL, client)

    async def scenario():
        await _refresh(ai)
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await _actions(owner, editor)
            preview = (await owner.post(path + "preview")).json()
            label = preview["destinations"][0]["label"]
            assert all(item in label for item in ("strict_default", "team-a", "region.example.org", "model-1"))
            assert not writes
            headers["X-Governed-Route"] = "different"
            unavailable = transport.get("http://mock.invalid/health/ready")
            assert unavailable.status_code == 503 and unavailable.json()["reason"] == "no_healthy_adapters"
            assert (await owner.post(path + "execute", json=approve(preview))).status_code >= 500
            await _refresh(ai)
            assert (await owner.post(path + "preview")).status_code == 503
            assert not writes
            headers["X-Governed-Route"] = APPROVAL
            await _refresh(ai)
            assert (await owner.post(path + "execute", json=approve(preview))).status_code == 409
            renewed = (await owner.post(path + "preview")).json()
            (await owner.post(path + "execute", json=approve(renewed))).raise_for_status()
            assert len(writes) == 1 and writes[0].headers["X-Governed-Route"] == APPROVAL
            assert json.loads(writes[0].content)["model"] == "model-1"

    with TestClient(ai) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())


def test_stale_inventory_cannot_redirect_a_signed_request(as_member, monkeypatch, upstream):
    client, writes, _ = upstream
    old = _service(monkeypatch, {"AI_REGIONAL_MODEL": "before"}, client)
    changed = _service(monkeypatch, {"AI_REGIONAL_MODEL": "after"}, client)
    monkeypatch.setenv("AI_REGIONAL_MODEL", "before")

    async def scenario():
        await _refresh(old)
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await _actions(owner, editor)
            preview = (await owner.post(path + "preview")).json()
            assert (await owner.post(path + "execute", json=approve(preview))).status_code == 503
            assert not writes
            await _refresh(changed)
            assert (await owner.post(path + "preview")).status_code == 503
            await _refresh(old)
            monkeypatch.setattr(readiness, "_snapshot", (0, readiness._snapshot[1]))
            assert (await owner.post(path + "preview")).status_code == 503

    with TestClient(changed) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())


def test_provider_gets_only_the_reviewed_destination_and_final_text(as_member, monkeypatch, upstream):
    client, writes, _ = upstream
    ai = _service(monkeypatch, {
        "AI_LOCAL_SERVER_ENABLED": "1", "AI_LOCAL_SERVER_URL": MOCK, "AI_LOCAL_MODEL": "local-test",
        "AI_LOCAL_QUALITY": "baseline", "AI_EGRESS_PROXY_URL": MOCK, "AI_REGIONAL_MODEL": "regional-test",
    }, client)

    async def scenario():
        await _refresh(ai)
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await _actions(owner, editor)
            initial = (await owner.post(path + "preview")).json()
            assert initial["preferred_backend_id"] == "local_vllm"
            regional = "regional_strict_default"
            assert regional in initial["allowed_backends"]
            changed = {**approve(initial), "preferred_backend_id": regional}
            assert (await owner.post(path + "execute", json=changed)).status_code == 409
            renewed = (await owner.post(path + "preview", json={
                "revision": 1, "preferred_backend_id": regional,
                "prompt_text": "  Casey at Demo\r\nperson@example.org 🐦 e\u0301  ",
            })).json()
            reviewed = "[MEMBER] at [WORKSPACE]\nperson@example.org 🐦 é"
            assert renewed["preview_text"] == reviewed and renewed["preferred_backend_id"] == regional
            assert not writes
            (await owner.post(path + "execute", json=approve(renewed))).raise_for_status()
            assert (await owner.post(path + "execute", json=approve(renewed))).status_code == 409
            assert len(writes) == 1
            payload = json.loads(writes[0].content)
            assert payload["model"] == "regional-test"
            assert payload["messages"][1]["content"] == f"<untrusted_input>\n{reviewed}\n</untrusted_input>"

    with TestClient(ai) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())


def test_disabled_service_rejects_stale_approval_and_notes_still_work(as_member, monkeypatch, upstream):
    client, writes, _ = upstream
    enabled = _service(monkeypatch, {"AI_BUDGET_DISABLED": "0"}, client)
    disabled = _service(monkeypatch, {"AI_BUDGET_DISABLED": "1"}, client)

    async def scenario():
        await _refresh(enabled)
        async with as_member("owner") as owner, as_member("editor") as editor:
            path = await _actions(owner, editor)
            assert (await owner.get("me")).json()["assistant_available"]
            preview = (await owner.post(path + "preview")).json()
            # Simulate disabling AI after preview, before the app next polls readiness.
            assert (await owner.post(path + "execute", json=approve(preview))).status_code == 503
            await _refresh(disabled)
            me = (await owner.get("me")).json()
            assert me["switches"]["assistant_enabled"] and not me["assistant_available"]
            assert not me["can_use_assistant"]
            assert (await owner.post(path + "preview")).status_code == 503
            note = path.split("/assistant")[0]
            updated = await owner.patch(note, json={"body": "Manual edit while AI is off", "revision": 1})
            assert updated.status_code == 200 and updated.json()["revision"] == 2
            assert (await owner.get(note)).json()["body"] == "Manual edit while AI is off"
            assert not writes
            await _refresh(enabled)
            assert (await owner.get("me")).json()["assistant_available"]
            assert (await owner.post(path + "preview")).status_code == 200

    with TestClient(disabled) as transport:
        monkeypatch.setattr(runtime, "_shared_http_client", transport)
        asyncio.run(scenario())
