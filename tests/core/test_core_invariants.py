"""Core platform invariant tests: AST layers, lean schema, crypto/AAD, scrypt2 bounds, XFF, cookies, ASGI body cap."""

from __future__ import annotations

import ast
import asyncio
import base64
import ipaddress
import json
import re
import secrets
import uuid
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from governed_core import app as core_app
from governed_core import catalogue, cookie_prefix, crypto, regions, registry, rules, tokens, web
from governed_core.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_SRC = REPO_ROOT / "packages/core/src/governed_core"
META_SRC = REPO_ROOT / "packages/metamodel/src/governed_metamodel"

INFRA_MODULES = {
    "log_privacy",
    "settings",
    "crypto",
    "regions",
    "catalogue",
    "db",
    "tokens",
    "limits",
    "web",
    "cookie_prefix",
    "rules",
}


def _setup_keys(monkeypatch) -> tuple[str, str]:
    k1 = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    k2 = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    lk = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setenv("DATA_KEYS", f"1:{k1}")
    monkeypatch.setenv("LOOKUP_KEY", lk)
    crypto.clear_key_cache()
    return k1, k2


def _imported_roots(path: Path) -> set[tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[tuple[str, ...]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(tuple(alias.name.split(".")))
        elif isinstance(node, ast.ImportFrom) and node.module:
            base = tuple(node.module.split("."))
            out.add(base)
            for alias in node.names:
                out.add((*base, alias.name))
    return out


def test_strict_downward_dag_and_lean_core_catalogue():
    # 1. metamodel never imports core, editions, fastapi, psycopg, or httpx,
    # and never embeds Compose service hostnames or deployment env vars.
    forbidden_meta = {"governed_core", "starter", "fastapi", "starlette", "psycopg", "sqlalchemy", "httpx"}
    forbidden_meta_tokens = ("ai-proxy", "mock-llm", "AI_EGRESS_PROXY_URL", "AI_LOCAL_SERVER_URL")
    for py in META_SRC.rglob("*.py"):
        for parts in _imported_roots(py):
            assert parts[0] not in forbidden_meta, f"{py.name} imported forbidden {parts}"
        src_text = py.read_text(encoding="utf-8")
        for token in forbidden_meta_tokens:
            assert token not in src_text, f"M2 module {py.name} must remain deployment-agnostic (found {token!r})"

    # 2. core never imports any edition; Infrastructure tier never imports Upper Core.
    for py in CORE_SRC.rglob("*.py"):
        rel = py.relative_to(CORE_SRC)
        top_mod = rel.parts[0].removesuffix(".py")
        for parts in _imported_roots(py):
            assert parts[0] != "starter", f"core module {rel} imported edition"
            if top_mod in INFRA_MODULES and parts[0] == "governed_core" and len(parts) >= 2:
                target = parts[1]
                assert target in INFRA_MODULES or target == "__init__", (
                    f"Infrastructure module {rel} imported upper core module {target!r}"
                )

    # Every table in the forward-only core chain must be declared in the catalogue.
    assert len(catalogue.CORE_TABLES) == 12
    sql_text = "\n".join(
        migration.read_text(encoding="utf-8") for migration in (CORE_SRC / "migrations/versions").glob("*.py")
    )
    created_tables = set(re.findall(r"CREATE TABLE public\.([a-z0-9_]+)", sql_text))
    assert created_tables == set(catalogue.CORE_TABLES.keys())


def test_aes_gcm_aad_rotation_and_scrypt2_dos_bounds(monkeypatch):
    k1, k2 = _setup_keys(monkeypatch)
    g1, g2 = uuid.uuid4(), uuid.uuid4()
    r1, r2 = uuid.uuid4(), uuid.uuid4()

    aad = crypto.place("notes", "title", g1, r1)
    ct = crypto.seal_text("top secret", aad)
    assert crypto.open_text(ct, aad) == "top secret"

    with pytest.raises(InvalidTag):
        crypto.open_text(ct, crypto.place("notes", "title", g1, r2))
    with pytest.raises(InvalidTag):
        crypto.open_text(ct, crypto.place("notes", "title", g2, r1))
    with pytest.raises(InvalidTag):
        crypto.open_text(ct, crypto.place("notes", "body", g1, r1))

    monkeypatch.setenv("DATA_KEYS", f"2:{k2},1:{k1}")
    crypto.clear_key_cache()
    assert crypto.open_text(ct, aad) == "top secret"
    ct2 = crypto.seal_text("rotated", aad)
    assert ct2 and ct2[1] == 2 and crypto.open_text(ct2, aad) == "rotated"

    hashed = rules.hash_secret("correct-horse-battery")
    assert hashed.startswith("scrypt2$32768$8$1$")
    assert rules.verify_secret("correct-horse-battery", hashed)
    assert not rules.verify_secret("wrong-passphrase", hashed)

    # M-02: Tampered/excessive scrypt2 parameters must return False safely without CPU/RAM DoS.
    _, _, r_s, p_s, salt_hex, digest_hex = hashed.split("$")
    assert not rules.verify_secret("correct-horse-battery", f"scrypt2$4194304${r_s}${p_s}${salt_hex}${digest_hex}")
    assert not rules.verify_secret("correct-horse-battery", f"scrypt2$3000${r_s}${p_s}${salt_hex}${digest_hex}")
    assert not rules.verify_secret("correct-horse-battery", f"scrypt2$32768$64${p_s}${salt_hex}${digest_hex}")
    assert not rules.verify_secret("correct-horse-battery", f"scrypt2$32768$8$1$0011${digest_hex}")


def test_settings_regions_and_fail_closed_client_ip():
    with pytest.raises(ValueError, match="wildcard"):
        Settings.from_env({"EDITION": "starter", "APP_ALLOWED_HOSTS": "*"})
    with pytest.raises(ValueError, match="required"):
        Settings.from_env({"EDITION": "starter", "APP_COOKIE_SECURE": "1"})
    with pytest.raises(ValueError, match="absolute"):
        Settings.from_env({"EDITION": "starter", "APP_CLIENT_DIR": "relative/path"})
    with pytest.raises(ValueError, match="APP_COOKIE_SAMESITE"):
        Settings.from_env({"EDITION": "starter", "APP_COOKIE_SAMESITE": "none"})

    proxies = (ipaddress.ip_network("172.30.20.10/32"),)
    assert web.resolve_client_ip("172.30.20.10", ["198.51.100.7, 172.30.20.10"], proxies) == "198.51.100.7"
    assert web.resolve_client_ip("203.0.113.5", ["198.51.100.7"], proxies) == "203.0.113.5"
    # H-02: Attacker garbage left of trusted hop is ignored, while malformed rightmost hop fails closed to direct IP!
    assert web.resolve_client_ip("172.30.20.10", ["garbage, 198.51.100.7"], proxies) == "198.51.100.7"
    assert web.resolve_client_ip("172.30.20.10", ["198.51.100.99, garbage"], proxies) == "172.30.20.10"
    assert web.resolve_client_ip("172.30.20.10", ["172.30.20.10"], proxies) == "172.30.20.10"

    assert regions.get("strict_default").name == "strict_default"
    assert regions.get("multi_region").allowed_regions == frozenset({"multi_region", "eu_example"})
    assert regions.floor_problems(regions.Region(name="too_short", activity_log_kept_days=7))
    assert regions.floor_problems(regions.Region(name="too_long", activity_log_kept_days=5000))
    assert regions.floor_problems(regions.Region(name="unlocked", floor_locked_levels=frozenset()))


def test_cookie_prefix_middleware_strict_attrs_and_deduplication():
    received_cookies: list[str] = []

    async def inner(scope, receive, send):
        for name, val in scope["headers"]:
            if name.lower() == b"cookie":
                received_cookies.append(val.decode("latin-1"))
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"set-cookie", b"app_session=abc; Path=/; HttpOnly; Secure; SameSite=Strict")],
        })
        await send({"type": "http.response.body", "body": b""})

    mw = cookie_prefix.CookiePrefixes(inner, enabled=True)
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    scope = {
        "type": "http",
        "headers": [(b"cookie", b"app_session=spoof; __Host-app_session=real; __Host-app_session=dup; other=1")],
    }
    asyncio.run(mw(scope, None, send))
    assert received_cookies == ["app_session=real; other=1"]
    set_cookie = dict(sent[0]["headers"])[b"set-cookie"].decode("latin-1")
    assert set_cookie.startswith("__Host-app_session=abc")

    # M-07: Substring smuggling like Path=/evil must fail __Host- validation.
    async def bad_inner(_scope, _receive, send_fn):
        await send_fn({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"set-cookie", b"app_session=abc; Path=/evil; Secure")],
        })

    with pytest.raises(ValueError, match="invariant violated"):
        asyncio.run(cookie_prefix.CookiePrefixes(bad_inner, enabled=True)({"type": "http", "headers": []}, None, send))

    assert tokens._validated_columns("export_tokens", ["token_hash", "group_id"]) == ("token_hash", "group_id")
    with pytest.raises(ValueError):
        tokens._validated_columns("groups", ["id"])
    with pytest.raises(ValueError):
        tokens._validated_columns("export_tokens", ["nonexistent_col"])


def test_pure_registry_validation_client_dir_and_asgi_body_cap(tmp_path):
    before_tables = dict(catalogue.TABLES)
    bad_ed = registry.Edition(
        name="bad_ed",
        group_type="workspace",
        roles=(
            registry.Role("owner", registry.OWNER, registry.OWNER_ONLY),
            registry.Role("managed", registry.MANAGED, frozenset({"export_data"})),
        ),
        tables={
            "groups": catalogue.Table(name="groups", scope="tenant", purpose="collision", plain=("id",), export=False),
            "extra_bad": catalogue.Table(name="extra_bad", scope="tenant", purpose="extra", plain=("id",), export=False),
        },
    )
    errs = registry.problems(bad_ed)
    assert any("MANAGED" in e for e in errs)
    assert any("collides" in e for e in errs)
    # L-03: registry.problems() must NEVER mutate global catalogue.TABLES!
    assert dict(catalogue.TABLES) == before_tables

    # Client dir validation allows svg/woff2/json/ico/png and rejects .py or symlinks.
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
    assert core_app.validate_client_dir(tmp_path) == tmp_path
    (tmp_path / "bad.py").write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported file type"):
        core_app.validate_client_dir(tmp_path)

    # H-01 & L-01: ASGI middleware enforces max_body_bytes (413) and CSRF (403) with full security headers!
    minimal_ed = registry.Edition(
        name="mini",
        group_type="workspace",
        roles=(registry.Role("owner", registry.OWNER, registry.CORE_PERMISSIONS),),
    )
    app = core_app.create_app(
        Settings(edition="mini", max_body_bytes=4096),
        minimal_ed,
        skip_db_startup_check=True,
    )

    async def _call(method: str, path: str, body: bytes, hdrs: list[tuple[bytes, bytes]]):
        status = 500
        out_hdrs: dict[str, str] = {}
        out_body = bytearray()
        sent_once = False

        async def recv():
            nonlocal sent_once
            if not sent_once:
                sent_once = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def snd(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
                for k, v in msg.get("headers", []):
                    out_hdrs[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif msg["type"] == "http.response.body":
                out_body.extend(msg.get("body", b""))

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [(b"host", b"127.0.0.1"), *hdrs],
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8000),
            },
            recv,
            snd,
        )
        return status, out_hdrs, bytes(out_body)

    st_csrf, h_csrf, b_csrf = asyncio.run(_call("POST", "/api/v1/groups", b"{}", []))
    assert st_csrf == 403 and json.loads(b_csrf)["error"]["code"] == "missing_app_header"
    assert "content-security-policy" in h_csrf and h_csrf["cache-control"] == "no-store"

    big = b"{" + b"x" * 5000 + b"}"
    st_big, h_big, b_big = asyncio.run(
        _call("POST", "/api/v1/groups", big, [(b"x-requested-with", b"governed-app")])
    )
    assert st_big == 413 and json.loads(b_big)["error"]["code"] == "payload_too_large"
    assert "content-security-policy" in h_big and h_big["x-frame-options"] == "DENY"
