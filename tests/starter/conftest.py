"""Keep edition registration and PostgreSQL state local to each starter test."""

import json
import os
import secrets
from contextlib import asynccontextmanager

import httpx
import pytest
from governed_core import catalogue, crypto, db, regions, registry
from governed_core.ai import readiness, runtime
from governed_core.ai.destinations import destinations
from governed_core.groups import db as groups
from governed_core.settings import Settings
from starter.edition import EDITION
from starter.main import create_app


@pytest.fixture(autouse=True)
def isolate_edition(monkeypatch):
    # install() updates TABLES in place. Give each test its own mapping.
    monkeypatch.setattr(catalogue, "TABLES", dict(catalogue.CORE_TABLES))
    monkeypatch.setattr(registry, "_active", None)
    monkeypatch.setattr(regions, "_active", None)


@pytest.fixture
def starter_db(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL 18 integration tests")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(db, "_pool", None)
    registry.install(EDITION, active_region=regions.install("strict_default"))
    try:
        yield db
    finally:
        db.close_pool()


@pytest.fixture
def workspace(starter_db, monkeypatch):
    monkeypatch.setattr(crypto, "_cache", {})
    monkeypatch.setenv("DATA_KEYS", "1:" + secrets.token_urlsafe(32))
    monkeypatch.setenv("LOOKUP_KEY", secrets.token_urlsafe(32))
    monkeypatch.setenv("AI_SHARED_SECRET", secrets.token_urlsafe(32))
    monkeypatch.setenv("AI_SERVICE_URL", "http://mock.invalid")
    monkeypatch.setenv("AI_EGRESS_PROXY_URL", "http://mock-llm:8080")
    mock = destinations(os.environ, "strict_default")[1]
    monkeypatch.setattr(readiness, "_snapshot", (float("inf"), {mock.id: mock.fingerprint}))
    app = create_app(Settings(edition="starter"), skip_db_startup_check=True)
    password = secrets.token_urlsafe(16)
    gid, owner = groups.create_group_with_owner(
        group_name="Demo", owner_username="owner", owner_display_name="Tia", passphrase=password,
    )
    try:
        groups.add_member(
            gid, username="editor", display_name="Casey", role_name="editor",
            passphrase=password, actor_id=owner["id"],
        )
        yield app, gid, password
    finally:
        groups.delete_group(gid)


@pytest.fixture
def as_member(workspace):
    @asynccontextmanager
    async def session(username):
        app, gid, password = workspace
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost/api/v1/",
            headers={"X-Requested-With": "governed-app"},
        ) as client:
            response = await client.post("session", json={
                "group_id": str(gid), "username": username, "passphrase": password,
            })
            response.raise_for_status()
            yield client

    return session


@pytest.fixture
def sent(monkeypatch):
    requests = []

    def capture(request):
        envelope = json.loads(request.content)
        requests.append(envelope)
        return httpx.Response(200, json={
            "backend_id": envelope["allowed_backends"][0], "output": {"action_items": ["Review plan"]},
        })

    with httpx.Client(transport=httpx.MockTransport(capture)) as client:
        monkeypatch.setattr(runtime, "_shared_http_client", client)
        yield requests
