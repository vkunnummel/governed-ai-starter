"""Start an isolated, mock-only Compose project and exercise the real Notes API."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import walkthrough

ROOT = Path(__file__).resolve().parents[2]


def environment(directory, project):
    # Keep local Docker access, never import application, Compose, proxy or provider settings.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "DOCKER_CONFIG", "BUILDX_CONFIG", "XDG_RUNTIME_DIR") if k in os.environ}
    env.update(
        COMPOSE_PROJECT_NAME=project, COMPOSE_DISABLE_ENV_FILE="1",
        COMPOSE_FILE=os.pathsep.join(("docker-compose.yml", "deploy/demo.compose.yml")),
        SECRETS_DIR=str(directory / "secrets"),
    )
    return env


def seed_legacy(compose):
    args = ("run", "--rm", "-T", "--no-deps")
    compose("--profile", "migrate", *args, "migrate", "alembic", "upgrade", "core_0001")
    compose("--profile", "migrate", *args, "migrate", "alembic", "upgrade", "starter_0001")
    code = (ROOT / "tests/demo/legacy.py").read_text()
    result = compose(*args, "app", "python", "-", input=code, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def launch(args, directory):
    project = "notesdemo_" + secrets.token_hex(8)
    env = environment(directory, project)

    def compose(*cmd, **kwargs):
        return subprocess.run(
            ["docker", "compose", "--profile", "dev-ai", *cmd], cwd=ROOT, env=env, text=True, check=True, **kwargs,
        )

    def count():
        query = ('import json, urllib.request; '
                 'print(json.load(urllib.request.urlopen("http://127.0.0.1:8080/demo/count", timeout=3))["calls"])')
        return int(compose("exec", "-T", "mock-llm", "python", "-c", query, stdout=subprocess.PIPE).stdout)

    # Refuse a remote Docker context. The app and its generated credentials must stay local.
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], env=env, text=True,
    ).strip()
    if not endpoint.startswith("unix://"):
        raise SystemExit("Use a local Docker Engine or Docker Desktop Unix socket for this demo.")
    config = json.loads(compose("config", "--format", "json", stdout=subprocess.PIPE).stdout)
    if config["name"] != project or set(config["services"]) != {"app", "ai", "mock-llm", "postgres"}:
        raise SystemExit("Unexpected Compose project or services. Stopping before setup.")
    print(f"Starting disposable demo {project}. Use synthetic data only.", flush=True)
    compose("build", "app", "ai")
    try:
        subprocess.run(["bash", "deploy/scripts/bootstrap_dev.sh", "--isolated"], env=env, cwd=ROOT, check=True)
        legacy = seed_legacy(compose) if args.upgrade else None
        compose("--profile", "migrate", "run", "--rm", "-T", "--no-deps", "migrate")
        compose("up", "-d", "--wait", "--wait-timeout", "120")
        endpoint = compose("port", "app", "8000", stdout=subprocess.PIPE).stdout.strip()
        if not endpoint.startswith("127.0.0.1:"):
            raise RuntimeError("The demo needs a loopback-only app port")
        base = "http://" + endpoint
        if legacy:
            walkthrough.check_upgrade(base, legacy)
        session = walkthrough.run(base, count)
        if args.browser:
            subprocess.run(
                [sys.executable, "tests/demo/browser.py"], cwd=ROOT, check=True, text=True,
                input=json.dumps(session),
            )
            if count() != 2:
                raise RuntimeError("Expected exactly one additional browser request")
        elif not args.check and sys.stdin.isatty():
            print(f"\nOpen {base} in two separate browser profiles. See docs/demo.md.")
            print(f"Northstar    {session['group_id']}    alex / casey")
            print(f"Harbor       {session['other_id']}    alex")
            print(f"Temporary passphrase for these synthetic accounts    {session['passphrase']}")
            while input("Type c for the mock call count, or press Enter to delete this demo. ").strip():
                print(f"Mock calls    {count()}")
    finally:
        # Only the random project created above owns these containers and the database volume.
        compose("down", "--volumes", "--timeout", "5")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="run unattended and exit after verification")
    parser.add_argument("--browser", action="store_true", help="also test Chromium conflict recovery (requires Playwright)")
    parser.add_argument("--upgrade", action="store_true", help="seed a core_0001 + starter_0001 database and verify upgrade to heads")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Use normal Python without -O to run the verification checks.")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with tempfile.TemporaryDirectory(prefix="notes-demo-") as directory:
        launch(args, Path(directory))


if __name__ == "__main__":
    main()
