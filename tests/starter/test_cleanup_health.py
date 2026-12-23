"""Cleanup status is shared across workers and never contains workspace details."""

import asyncio
import logging
from dataclasses import replace

import httpx
from governed_core import app as core_app
from governed_core import db, registry
from governed_core.groups import db as groups


def _health(app, expected="ok"):
    async def probe():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.get("/health/cleanup")
            assert response.headers["cache-control"] == "no-store"
            assert response.status_code == (200 if expected == "ok" else 503)
            assert response.json()["status"] == expected
            assert (await client.get("/health")).json() == {"status": "ok"}
            return response.json()

    return asyncio.run(probe())


def test_workspace_rollback_preserves_last_success_and_other_cleanup(workspace, monkeypatch, caplog):
    app, first, _ = workspace
    second, _ = groups.create_group_with_owner(
        group_name="Hidden workspace", owner_username="second", owner_display_name="Second", passphrase=None,
    )
    caplog.set_level(logging.WARNING, logger="governed_core")
    # Limit the real retention work to the two disposable workspaces.
    monkeypatch.setattr(core_app, "_clean_system_tables", lambda: [{"group_id": first}, {"group_id": second}])
    try:
        core_app.clean_up_once()
        baseline = _health(app)
        assert baseline["last_success_at"] == baseline["last_finished_at"]
        for gid in (first, second):
            with db.connect(gid) as c:
                c.execute(
                    "INSERT INTO ai_previews (group_id, binding_hash, expires_at) VALUES (%s, 'fixture', now())",
                    (gid,),
                )

        def broken_hook(gid, _conn):
            if gid == first:
                raise RuntimeError(f"Sensitive detail: {gid} Hidden workspace")

        ed = registry.edition()
        monkeypatch.setattr(registry, "_active", replace(ed, retention=(*ed.retention, broken_hook)))
        core_app.clean_up_once()
        db.close_pool()  # A new worker must see the same result.
        failed = _health(app, "degraded")
        assert failed["last_workspace_failures"] == 1 and not failed["last_system_failure"]
        assert failed["failed_sweeps"] == baseline["failed_sweeps"] + 1
        assert failed["last_success_at"] == baseline["last_success_at"] < failed["last_finished_at"]
        assert "workspace_failures=1" in caplog.text
        for marker in (str(first), str(second), "Sensitive detail", "Hidden workspace", "RuntimeError"):
            assert marker not in str(failed) + caplog.text
        for gid in (first, second):
            with db.connect(gid) as c:
                assert bool(c.execute("SELECT 1 FROM ai_previews").fetchone()) == (gid == first)

        monkeypatch.setattr(registry, "_active", ed)
        with db.only_one_worker() as held:
            assert held
            core_app.clean_up_once()
            assert _health(app, "degraded") == failed
        core_app.clean_up_once()
        recovered = _health(app)
        assert recovered["last_success_at"] > failed["last_finished_at"]
        assert recovered["failed_sweeps"] == failed["failed_sweeps"]
        assert recovered["last_workspace_failures"] == 0
        with db.connect(first) as c:
            assert not c.execute("SELECT 1 FROM ai_previews").fetchall()
    finally:
        groups.delete_group(second)


def test_system_failure_staleness_and_database_outage(workspace, monkeypatch, caplog):
    app, _, _ = workspace
    monkeypatch.setattr(core_app, "_clean_system_tables", lambda: [])
    core_app.clean_up_once()
    baseline = _health(app)

    def outage():
        raise RuntimeError("sensitive diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(core_app, "_clean_system_tables", outage)
        core_app.clean_up_once()
        failed = _health(app, "degraded")
        assert failed["last_system_failure"] and not failed["last_workspace_failures"]
        assert failed["failed_sweeps"] == baseline["failed_sweeps"] + 1
        assert failed["last_success_at"] == baseline["last_success_at"]
        patch.setattr(core_app, "CLEANUP_SECONDS", 0)
        assert _health(app, "overdue")["overdue"]
        patch.setattr(db, "connect", outage)
        assert _health(app, "unavailable") == {"status": "unavailable"}
    assert "sensitive diagnostic" not in caplog.text
    core_app.clean_up_once()
    assert not _health(app)["last_system_failure"]


def test_scheduler_retries_after_a_failure_outside_the_lock(monkeypatch, caplog):
    attempts = []

    def sweep():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("sensitive connection error")

    async def scenario():
        task = asyncio.create_task(core_app._cleanup_loop())
        try:
            async with asyncio.timeout(3):
                while len(attempts) < 2:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    monkeypatch.setattr(core_app, "clean_up_once", sweep)
    monkeypatch.setattr(core_app, "CLEANUP_SECONDS", 0.01)
    asyncio.run(scenario())
    assert "Cleanup worker failed" in caplog.text
    assert "sensitive connection error" not in caplog.text
