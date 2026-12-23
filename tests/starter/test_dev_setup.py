"""Use disposable paths and synthetic data for setup and recovery checks."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from governed_core import crypto
from governed_core.groups.db import create_group_with_owner
from governed_metamodel.secret_files import parse_secret_file
from starter.notes.db import create_note, get_note

ROOT = Path(__file__).resolve().parents[2]
INIT = ROOT / "deploy/scripts/init_dev.sh"
FILES = {"postgres_password", "app.env", "owner.env", "key.env", "ai.env", "ai_provider_key"}


def _init(directory, *, check=True):
    return subprocess.run([INIT, directory], capture_output=True, text=True, check=check)


def _snapshot(directory):
    return {f.name: (f.read_bytes(), f.stat().st_mode, f.stat().st_mtime_ns) for f in directory.iterdir()}


def test_repeat_setup_preserves_credentials_and_custom_provider_key(tmp_path):
    directory = tmp_path / "secret files"
    _init(directory)
    assert directory.stat().st_mode & 0o777 == 0o700
    before = _snapshot(directory)
    assert set(before) == FILES
    assert all(content and mode & 0o777 == 0o644 for content, mode, _ in before.values())
    provider = directory / "ai_provider_key"
    provider.write_text("custom-test-key\n")
    provider.chmod(0o600)
    customized = _snapshot(directory)
    result = _init(directory)
    assert _snapshot(directory) == customized
    assert "custom-test-key" not in result.stdout + result.stderr


@pytest.mark.parametrize("filename", sorted(FILES))
def test_partial_setup_stops_before_writing(tmp_path, filename):
    _init(tmp_path)
    (tmp_path / filename).unlink()
    before = _snapshot(tmp_path)
    result = _init(tmp_path, check=False)
    assert result.returncode != 0
    assert "Restore" in result.stderr
    assert _snapshot(tmp_path) == before


def test_empty_or_linked_key_is_not_a_fresh_install(tmp_path):
    directory = tmp_path / "secrets"
    _init(directory)
    key = directory / "key.env"
    for incomplete in (b"", b"DATA_KEYS=1:partial\n"):
        key.write_bytes(incomplete)
        before = _snapshot(directory)
        assert _init(directory, check=False).returncode != 0
        assert _snapshot(directory) == before
    key.unlink()
    target = tmp_path / "missing"
    key.symlink_to(target)
    assert _init(directory, check=False).returncode != 0
    assert not target.exists()


def test_bootstrap_preserves_env_and_stops_for_orphaned_volume(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    # Stand in for Compose so this test never contacts a developer's Docker daemon.
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/sh
case "$*" in
  'compose config --format json')
    echo '{"volumes":{"pgdata":{"name":"demo_pgdata"}},"secrets":{"app_env":{"file":"custom/app.env"}}}' ;;
  'volume ls '*) echo "${TEST_VOLUME:-}" ;;
  'compose up -d --wait postgres') ;;
  'compose exec '*) cat >/dev/null ;;
  *) exit 1 ;;
esac
""")
    docker.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    script = tmp_path / "deploy/scripts/bootstrap_dev.sh"
    env = tmp_path / ".env"
    directory = tmp_path / "custom"
    monkeypatch.setenv("TEST_VOLUME", "demo_pgdata")
    assert subprocess.run([script], cwd=tmp_path).returncode != 0
    assert not env.exists() and not directory.exists()

    monkeypatch.delenv("TEST_VOLUME")
    subprocess.run([script], cwd=tmp_path, check=True)
    assert "\nAI_EGRESS_PROXY_URL=http://mock-llm:8080\n" in env.read_text()
    before = _snapshot(directory)
    env.write_text("SECRETS_DIR=custom\nAPP_LOCAL_PORT=9123\n")
    monkeypatch.setenv("TEST_VOLUME", "demo_pgdata")
    subprocess.run([script], cwd=tmp_path, check=True)
    assert env.read_text() == "SECRETS_DIR=custom\nAPP_LOCAL_PORT=9123\n"
    assert _snapshot(directory) == before


def test_encrypted_note_survives_reinitialization(tmp_path, monkeypatch, starter_db):
    def reload_keys():
        _init(tmp_path)
        for name, value in parse_secret_file((tmp_path / "key.env").read_text()).items():
            monkeypatch.setenv(name, value)
        crypto.clear_key_cache()

    monkeypatch.setattr(crypto, "_cache", {})
    reload_keys()
    with starter_db.connect() as conn, conn.transaction(force_rollback=True):
        group_id, owner = create_group_with_owner(
            group_name="Demo", owner_username="demo", owner_display_name="Demo Owner",
            passphrase=None, conn=conn,
        )
        note = create_note(
            group_id, owner["id"], title="Launch", body="Keep this note",
            tags=[], visibility="private", conn=conn,
        )
        reload_keys()
        assert get_note(group_id, note["id"], conn=conn)["body"] == "Keep this note"
