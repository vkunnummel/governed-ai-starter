"""Tests for the stateless server-proxied AI runtime and config-only egress proxy."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from governed_metamodel import (
    RESTRICTED,
    SHARED,
    Authority,
    CapabilityRole,
    QualityTier,
    SecretFileError,
    load_secret_files,
    parse_secret_file,
    sign_envelope,
)
from server.adapters import (
    StructuredLLMTask,
    TaskPayloadError,
    UpstreamAdapterError,
    extract_json_object,
    sanitize_output,
    sanitize_text,
)
from server.main import MonthlyBudgetTracker, ReplayCache, create_app
from server.routing import choose_backend
from server.settings import FORBIDDEN_KEY_ENV_VARS, Settings, SettingsError

REPO_ROOT = Path(__file__).resolve().parents[2]
SECRET = "shared-hmac-secret-0123456789abcdef"


async def _asgi_call(
    app,
    method: str,
    path: str,
    *,
    body: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers = list(headers or [])
    req_headers.setdefault if hasattr(req_headers, "setdefault") else None
    if not any(k.lower() == b"host" for k, _ in req_headers):
        req_headers.append((b"host", b"127.0.0.1"))
    if body and not any(k.lower() == b"content-length" for k, _ in req_headers):
        req_headers.append((b"content-length", str(len(body)).encode("ascii")))

    sent_req = False
    status = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def receive():
        nonlocal sent_req
        if not sent_req:
            sent_req = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
            for k, v in msg.get("headers", []):
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": req_headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8003),
    }
    await app(scope, receive, send)
    return status, resp_headers, b"".join(chunks)


def test_settings_rejects_provider_keys_hyphens_and_short_secrets():
    with pytest.raises(SettingsError, match="not set"):
        Settings.from_env({})
    with pytest.raises(SettingsError, match="at least"):
        Settings.from_env({"AI_SHARED_SECRET": "short"})
    for var in FORBIDDEN_KEY_ENV_VARS:
        with pytest.raises(SettingsError, match="egress proxy"):
            Settings.from_env({"AI_SHARED_SECRET": SECRET, var: "sk-live-secret"})
    with pytest.raises(SettingsError, match="credentials"):
        Settings.from_env(
            {"AI_SHARED_SECRET": SECRET, "AI_EGRESS_PROXY_URL": "http://user:pass@proxy:8080"}
        )
    # M-04: Hyphens in AI_REGION must be rejected so regional_<region> is always a valid IDENT_RE.
    with pytest.raises(SettingsError, match="AI_REGION"):
        Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_REGION": "eu-west-1"})

    cfg = Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_REGION": "region_a"})
    assert cfg.regional_backend_id == "regional_region_a"
    assert cfg.local_backend_id == "local_vllm"
    assert cfg.non_regional_backend_id == "non_regional_cloud"


def test_secret_files_parse_and_non_echoing_errors(tmp_path):
    p = tmp_path / "ai.env"
    p.write_text("# comment\nAI_SHARED_SECRET=secret-value-1234567890\n", encoding="utf-8")
    env = {"SECRET_FILES": str(p)}
    load_secret_files(env)
    assert env["AI_SHARED_SECRET"] == "secret-value-1234567890"

    with pytest.raises(SecretFileError) as exc:
        parse_secret_file("bad line with SUPER_SECRET_VALUE")
    assert "SUPER_SECRET_VALUE" not in str(exc.value)


def test_replay_cache_and_monthly_budget():
    cache = ReplayCache(max_entries=2)
    assert cache.register("req-1", expires_at=100, now=50)
    assert not cache.register("req-1", expires_at=100, now=60)
    assert cache.register("req-1", expires_at=200, now=101)

    budget = MonthlyBudgetTracker(cap=2)
    assert budget.has_capacity()
    assert budget.consume()
    assert budget.consume()
    assert not budget.has_capacity()
    assert not budget.consume()


def test_sanitizer_strips_html_and_urls_while_preserving_math_comparisons():
    nested = sanitize_text("<scr<script>ipt>alert(1)</scr</script>ipt> visit https://evil.example/x now")
    assert "<script" not in nested and "https://" not in nested
    assert sanitize_text("<b>hello</b> visit https://evil.example/x now") == "hello visit now"
    assert sanitize_text("click javascript:alert(1) or www.evil.test") == "click or"
    # Standalone clinical/mathematical comparisons must NOT be destroyed!
    assert sanitize_text("Potassium < 3.5 mmol/L and BP > 180") == "Potassium < 3.5 mmol/L and BP > 180"

    cleaned = sanitize_output({"<b>key</b>": ["hello <a href='x'>world</a>", "mailto:a@b.c"]})
    assert cleaned == {"key": ["hello world", ""]}

    deep: dict = {}
    cur = deep
    for _ in range(25):
        cur["a"] = {}
        cur = cur["a"]
    with pytest.raises(UpstreamAdapterError, match="depth"):
        sanitize_output(deep)

    assert extract_json_object('```json\n{"ok": true}\n```') == {"ok": True}


def test_server_tier_routing_quality_and_custom_lattice_levels():
    cfg = Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_REGION": "region_a"})
    all_three = frozenset({"local_vllm", "regional_region_a", "non_regional_cloud"})

    # STANDARD quality prefers local_vllm (privacy_rank=4) over regional (3) and non-regional (1).
    env_std = sign_envelope(
        capability_id="suggest_actions",
        capability_role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        required_quality=QualityTier.STANDARD,
        effective_sensitivity=RESTRICTED,
        allowed_backends=tuple(sorted(all_three)),
        payload={"task_kind": "structured_llm", "instruction": "Do X", "user_input": "Text", "output_schema": {"type": "object"}},
        secret=SECRET,
    )
    assert choose_backend(env_std, cfg, available_ids=all_three).id == "local_vllm"

    # BASELINE quality skips local_vllm (STANDARD) and routes to regional_region_a (BASELINE).
    env_base = sign_envelope(
        capability_id="suggest_actions",
        capability_role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        required_quality=QualityTier.BASELINE,
        effective_sensitivity="phi",  # Custom clinical lattice sensitivity works without hardcoding!
        allowed_backends=("local_vllm", "regional_region_a"),
        payload={"task_kind": "structured_llm", "instruction": "Do X", "user_input": "Text", "output_schema": {"type": "object"}},
        secret=SECRET,
    )
    assert choose_backend(env_base, cfg, available_ids=all_three).id == "regional_region_a"
    assert choose_backend(env_base, cfg, available_ids=frozenset({"non_regional_cloud"})) is None

    with pytest.raises(TaskPayloadError):
        StructuredLLMTask.from_payload({"task_kind": "unknown"})


def test_ai_fastapi_endpoint_hmac_replay_tamper_and_sanitization():
    cfg = Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_REGION": "strict_default", "AI_MAX_BODY_BYTES": "4096"})

    class FakeAdapter:
        def execute(self, task: StructuredLLMTask):
            return {"action_items": ["Review <b>plan</b> at https://evil.test", "Keep K < 3.5 check"]}

        def close(self) -> None:
            pass

    app = create_app(cfg, adapters={"regional_strict_default": FakeAdapter()})

    status, hdrs, body = asyncio.run(_asgi_call(app, "GET", "/health/ready"))
    assert status == 200 and json.loads(body)["ready"] is True
    assert hdrs["x-content-type-options"] == "nosniff"

    env = sign_envelope(
        capability_id="suggest_action_items",
        capability_role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        required_quality=QualityTier.BASELINE,
        effective_sensitivity=SHARED,
        allowed_backends=("regional_strict_default",),
        payload={
            "task_kind": "structured_llm",
            "instruction": "Suggest actions",
            "user_input": "Title: Sprint",
            "output_schema": {"type": "object"},
        },
        secret=SECRET,
    )
    raw_env = json.dumps(env.to_dict()).encode("utf-8")

    # 1. Valid request succeeds and sanitizes HTML/URLs while preserving '< 3.5'.
    st1, h1, b1 = asyncio.run(
        _asgi_call(app, "POST", "/v1/execute", body=raw_env, headers=[(b"content-type", b"application/json")])
    )
    assert st1 == 200
    parsed = json.loads(b1)
    assert parsed["backend_id"] == "regional_strict_default"
    assert parsed["output"] == {"action_items": ["Review plan at", "Keep K < 3.5 check"]}
    assert h1["cache-control"] == "no-store"

    # 2. Replaying the exact same SignedEnvelope is rejected with 401 envelope_replayed + security headers.
    st2, h2, b2 = asyncio.run(
        _asgi_call(app, "POST", "/v1/execute", body=raw_env, headers=[(b"content-type", b"application/json")])
    )
    assert st2 == 401 and json.loads(b2)["error"]["code"] == "envelope_replayed"
    assert h2["x-frame-options"] == "DENY"

    # 3. Tampered signature is rejected with 401 invalid_signature.
    tampered = json.dumps(replace(env, signature="0" * 64).to_dict()).encode("utf-8")
    st3, _, b3 = asyncio.run(
        _asgi_call(app, "POST", "/v1/execute", body=tampered, headers=[(b"content-type", b"application/json")])
    )
    assert st3 == 401 and json.loads(b3)["error"]["code"] == "invalid_signature"

    # 4. Oversized payload (> 4096 bytes) is rejected with 413 too_large before parsing.
    st4, _, b4 = asyncio.run(
        _asgi_call(app, "POST", "/v1/execute", body=b"{" + b" " * 5000 + b"}", headers=[(b"content-type", b"application/json")])
    )
    assert st4 == 413 and json.loads(b4)["error"]["code"] == "too_large"


def test_nginx_proxy_template_hardening():
    tpl = (REPO_ROOT / "services/ai-proxy/nginx.conf.template").read_text(encoding="utf-8")
    for required in (
        "server_tokens off;",
        "proxy_pass_request_headers off;",
        "proxy_redirect off;",
        "proxy_max_temp_file_size 0;",
        "proxy_ssl_verify on;",
        "proxy_ssl_server_name on;",
        "proxy_ssl_protocols TLSv1.2 TLSv1.3;",
        'if ($args != "")',
        "location = /v1/chat/completions",
    ):
        assert required in tpl


def _signed_action():
    envelope = sign_envelope(
        capability_id="suggest_action_items", capability_role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT, required_quality=QualityTier.BASELINE, effective_sensitivity=SHARED,
        allowed_backends=("regional_strict_default",), secret=SECRET,
        payload={
            "task_kind": "structured_llm", "instruction": "Suggest actions",
            "user_input": "Title: Sprint", "output_schema": {"type": "object"},
        },
    )
    return json.dumps(envelope.to_dict()).encode()


def _send(app, body):
    status, _, reply = asyncio.run(_asgi_call(
        app, "POST", "/v1/execute", body=body, headers=[(b"content-type", b"application/json")],
    ))
    return status, json.loads(reply)


def _assert_unavailable(app, reason):
    for path in ("/health", "/health/live"):
        status, _, body = asyncio.run(_asgi_call(app, "GET", path))
        assert status == 200 and json.loads(body) == {"status": "ok"}
    status, headers, body = asyncio.run(_asgi_call(app, "GET", "/health/ready"))
    assert status == 503 and headers["cache-control"] == "no-store"
    assert json.loads(body) == {
        "ready": False, "reason": reason, "destinations": {},
        "regional_configured": False, "configured_backends": [],
    }


def test_disabled_and_empty_runtime_remain_live_without_dispatch():
    class UnexpectedAdapter:
        def execute(self, _task):
            pytest.fail("disabled service dispatched a request")

    disabled = Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_BUDGET_DISABLED": "1"})
    with pytest.raises(SettingsError, match="AI_BUDGET_DISABLED"):
        Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_BUDGET_DISABLED": "invalid"})
    for app, reason in (
        (create_app(disabled, adapters={disabled.regional_backend_id: UnexpectedAdapter()}), "disabled"),
        (create_app(replace(disabled, budget_disabled=False)), "no_adapters"),
    ):
        _assert_unavailable(app, reason)
        assert _send(app, _signed_action()) == (503, {"error": {"code": "assistant_unavailable"}})


def test_budget_and_replay_history_are_process_local(monkeypatch):
    cfg = Settings.from_env({"AI_SHARED_SECRET": SECRET, "AI_MONTHLY_REQUEST_CAP": "1"})
    calls = []

    class Adapter:
        def execute(self, task):
            calls.append(task)
            return {"action_items": ["Plan"]}

    def start():
        return create_app(cfg, adapters={cfg.regional_backend_id: Adapter()})

    monkeypatch.setattr("server.main._current_utc_month", lambda: "2026-01")
    first = start()
    request = _signed_action()
    assert _send(first, request)[0] == 200
    assert _send(first, request)[0] == 401
    assert _send(first, _signed_action())[0] == 503
    _assert_unavailable(first, "budget_exhausted")
    assert len(calls) == 1

    restarted = start()
    assert _send(restarted, request)[0] == 200
    assert len(calls) == 2
    monkeypatch.setattr("server.main._current_utc_month", lambda: "2026-02")
    assert asyncio.run(_asgi_call(first, "GET", "/health/ready"))[0] == 200
    assert _send(first, request)[0] == 401  # UTC rollover does not clear replay history.
    assert _send(first, _signed_action())[0] == 200
    assert len(calls) == 3


def test_readiness_probes_adapters_concurrently():
    import threading

    from server.adapters import RegionalOpenAIAdapter

    cfg = Settings.from_env({
        "AI_SHARED_SECRET": SECRET,
        "AI_LOCAL_SERVER_URL": "http://mock-llm:8080",
        "AI_EGRESS_PROXY_URL": "http://mock-llm:8080",
    })
    both_in_flight = threading.Barrier(2, timeout=2.0)

    class BrokenAdapter(RegionalOpenAIAdapter):
        def route_ready(self) -> bool:
            both_in_flight.wait()
            return False

    class HealthyAdapter(RegionalOpenAIAdapter):
        def route_ready(self) -> bool:
            both_in_flight.wait()
            return True

    app = create_app(
        cfg,
        adapters={
            cfg.local_backend_id: BrokenAdapter("http://mock-llm:8080", model="m1", http_client=object()),
            cfg.regional_backend_id: HealthyAdapter("http://mock-llm:8080", model="m2", http_client=object()),
        },
    )
    status, _, body = asyncio.run(_asgi_call(app, "GET", "/health/ready"))
    data = json.loads(body)
    assert not both_in_flight.broken
    assert status == 200 and data["ready"] is True
    assert data["configured_backends"] == [cfg.regional_backend_id]
