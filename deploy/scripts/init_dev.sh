#!/usr/bin/env bash
# Generate local development secret files under ./.secrets (never commit .secrets/).
set -euo pipefail

SECRETS_DIR="${1:-./.secrets}"
mkdir -p "$SECRETS_DIR"
# 0700 on the parent directory blocks traversal by any other host user on POSIX,
# while 0644 on individual files lets non-root container UIDs (10010/10001/101)
# read Docker Compose bind-mounted /run/secrets/* files without root privileges.
chmod 700 "$SECRETS_DIR"

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }
rand_key() { python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"; }

PG_PASS="$(rand)"
OWNER_PASS="$(rand)"
APP_PASS="$(rand)"
AI_SECRET="$(rand)"

umask 022
printf '%s\n' "$PG_PASS" > "$SECRETS_DIR/postgres_password"
printf 'DATABASE_URL=postgresql://app_runtime:%s@postgres:5432/governed_app\nAI_SHARED_SECRET=%s\n' "$APP_PASS" "$AI_SECRET" > "$SECRETS_DIR/app.env"
printf 'MIGRATION_DATABASE_URL=postgresql://app_owner:%s@postgres:5432/governed_app\n' "$OWNER_PASS" > "$SECRETS_DIR/owner.env"
printf 'DATA_KEYS=1:%s\nLOOKUP_KEY=%s\n' "$(rand_key)" "$(rand_key)" > "$SECRETS_DIR/key.env"
printf 'AI_SHARED_SECRET=%s\n' "$AI_SECRET" > "$SECRETS_DIR/ai.env"
if [ ! -f "$SECRETS_DIR/ai_provider_key" ]; then
  printf '# Paste your OpenAI-compatible provider key here when using --profile ai\n' > "$SECRETS_DIR/ai_provider_key"
fi
chmod 644 "$SECRETS_DIR"/postgres_password "$SECRETS_DIR"/app.env "$SECRETS_DIR"/owner.env "$SECRETS_DIR"/key.env "$SECRETS_DIR"/ai.env "$SECRETS_DIR"/ai_provider_key

echo "Created local dev secrets in $SECRETS_DIR (dir 0700, files 0644 for non-root container UIDs)."
echo "Next steps:"
echo "  1. cp deploy/env.example .env"
echo "  2. docker compose up -d postgres"
echo "  3. Bootstrap roles & run migrations: see README.md Quickstart"
