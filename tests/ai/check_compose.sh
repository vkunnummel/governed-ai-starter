#!/usr/bin/env bash
# Inspect resolved service configuration without starting containers or printing environment values.
set -euo pipefail

for profile in ai dev-ai; do
  for disabled in 0 1; do
    AI_BUDGET_DISABLED="$disabled" docker compose --env-file /dev/null --profile "$profile" config --format json |
      python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
ai = services["ai"]
assert ai["environment"]["AI_BUDGET_DISABLED"] == sys.argv[1]
assert "/health/live" in " ".join(ai["healthcheck"]["test"])
assert "ai" not in services["app"].get("depends_on", {})
' "$disabled"
  done
done

# Check the disposable demo overlay against conflicting host and .env settings.
PYTHONPATH=deploy/scripts python3 - <<'PY'
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import demo

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "deploy").mkdir()
    for path in ("docker-compose.yml", "deploy/demo.compose.yml"):
        shutil.copyfile(path, root / path)
    (root / ".env").write_text("AI_REGIONAL_MODEL=unwanted\nAPP_BIND_ADDR=0.0.0.0\n")
    os.environ.update(COMPOSE_PROFILES="ai", AI_EGRESS_PROXY_URL="https://unwanted.invalid",
                      AI_LOCAL_SERVER_ENABLED="1", SECRETS_DIR="/unwanted", COMPOSE_PROJECT_NAME="unwanted")
    env = demo.environment(root, "notesdemo_test")
    command = ["docker", "compose", "--profile", "dev-ai", "config", "--format", "json"]
    config = json.loads(subprocess.check_output(command, cwd=root, env=env))
    assert "unwanted" not in json.dumps(config)
    assert config["volumes"]["pgdata"]["name"] == "notesdemo_test_pgdata"
    assert all(Path(s["file"]).parent == root / "secrets" for s in config["secrets"].values())
    services = config["services"]
    assert set(services) == {"postgres", "app", "ai", "mock-llm"}
    assert services["app"]["environment"]["AI_LOCAL_SERVER_ENABLED"] == "0"
    for name in ("app", "ai"):
        assert services[name]["environment"]["AI_EGRESS_PROXY_URL"] == "http://mock-llm:8080"
    port, = [port for service in services.values() for port in service.get("ports", [])]
    assert port["host_ip"] == "127.0.0.1" and port["target"] == 8000 and not port.get("published")
PY
