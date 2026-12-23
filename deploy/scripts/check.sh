#!/usr/bin/env bash
# Local CI mirror: lint, test suite, static security scan, and dependency audit.
set -euo pipefail

ruff check packages editions services tests deploy/scripts
pytest -q
bandit -r packages editions services/ai/server --severity-level medium --confidence-level medium -q
if command -v pip-audit >/dev/null 2>&1; then
  tmp_req="$(mktemp)"
  trap 'rm -f "$tmp_req"' EXIT
  grep -v '^-e ' requirements.txt > "$tmp_req"
  pip-audit -r "$tmp_req"
  pip-audit -r services/ai/requirements.txt
fi
