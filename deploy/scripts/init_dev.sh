#!/usr/bin/env bash
# Generate local development secret files under ./.secrets (never commit .secrets/).
set -euo pipefail

SECRETS_DIR="${1:-./.secrets}"
files=(postgres_password app.env owner.env key.env ai.env ai_provider_key)

# Never mix a new key set with credentials from an earlier installation.
if [[ -L "$SECRETS_DIR" ]]; then
  echo "Refusing a symlinked secrets directory. Use its real path." >&2
  exit 1
fi
if [[ -d "$SECRETS_DIR" ]]; then
  complete=true
  for file in "${files[@]}"; do
    path="$SECRETS_DIR/$file"
    if [[ -L "$path" || ! -f "$path" || ! -s "$path" ]]; then
      complete=false
    fi
  done
  if [[ "$complete" == true ]] &&
      grep -Eq '^DATA_KEYS=.+' "$SECRETS_DIR/key.env" &&
      grep -Eq '^LOOKUP_KEY=.+' "$SECRETS_DIR/key.env" &&
      grep -Eq '^MIGRATION_DATABASE_URL=.+' "$SECRETS_DIR/owner.env" &&
      grep -Eq '^DATABASE_URL=.+' "$SECRETS_DIR/app.env" &&
      grep -Eq '^AI_SHARED_SECRET=.+' "$SECRETS_DIR/app.env" &&
      grep -Eq '^AI_SHARED_SECRET=.+' "$SECRETS_DIR/ai.env"; then
    echo "Keeping existing dev secrets in $SECRETS_DIR unchanged."
    exit 0
  fi
  shopt -s nullglob dotglob
  entries=("$SECRETS_DIR"/*)
  if (( ${#entries[@]} )); then
    echo "Incomplete or unsafe secrets in $SECRETS_DIR. Restore the matching backup before continuing." >&2
    exit 1
  fi
fi

umask 077
mkdir -p -- "$SECRETS_DIR"
# 0700 on the parent directory blocks traversal by any other host user on POSIX,
# while 0644 on individual files lets non-root container UIDs (10010/10001/101)
# read Docker Compose bind-mounted /run/secrets/* files without root privileges.
chmod 700 -- "$SECRETS_DIR"

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }
rand_key() { python3 -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"; }

PG_PASS="$(rand)"
OWNER_PASS="$(rand)"
APP_PASS="$(rand)"
AI_SECRET="$(rand)"
DATA_KEY="$(rand_key)"
LOOKUP_KEY="$(rand_key)"

# Exclusive redirects also guard against two initializers racing after preflight.
set -o noclobber
umask 022
printf '%s\n' "$PG_PASS" > "$SECRETS_DIR/postgres_password"
printf 'DATABASE_URL=postgresql://app_runtime:%s@postgres:5432/governed_app\nAI_SHARED_SECRET=%s\n' "$APP_PASS" "$AI_SECRET" > "$SECRETS_DIR/app.env"
printf 'MIGRATION_DATABASE_URL=postgresql://app_owner:%s@postgres:5432/governed_app\n' "$OWNER_PASS" > "$SECRETS_DIR/owner.env"
printf 'DATA_KEYS=1:%s\nLOOKUP_KEY=%s\n' "$DATA_KEY" "$LOOKUP_KEY" > "$SECRETS_DIR/key.env"
printf 'AI_SHARED_SECRET=%s\n' "$AI_SECRET" > "$SECRETS_DIR/ai.env"
printf '# Paste your OpenAI-compatible provider key here when using --profile ai\n' > "$SECRETS_DIR/ai_provider_key"

echo "Created local dev secrets in $SECRETS_DIR (dir 0700, files 0644 for non-root container UIDs)."
