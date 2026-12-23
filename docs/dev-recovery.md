# Local setup and recovery

Use `./deploy/scripts/bootstrap_dev.sh` from the repository root for the local demo. It reads the effective secret directory and volume name from Compose. It checks for a database volume before generating secrets, creates a mock configuration only if `.env` is absent, waits for PostgreSQL to accept TCP connections, and provisions the roles.

The lower-level `./deploy/scripts/init_dev.sh [directory]` works without Docker. It has no information about database volumes. Use it on an empty directory only for a new installation.

| State | Expected behavior |
| --- | --- |
| New database and empty secret directory | Generate one set of credentials and encryption keys. |
| All six nonempty regular files present | Leave contents and permissions unchanged. File presence alone cannot prove these keys match the database. |
| Missing, empty or symlinked file in an existing set | Stop before creating replacements. Recover the original set. |
| Existing Compose database volume and missing key file | Bootstrap stops even if the entire directory is gone. |

## Keep a recoverable backup

1. Save a synthetic note, record its title and workspace ID, and stop writes while taking the backup. Leave PostgreSQL running.
2. Save a PostgreSQL custom-format dump to an encrypted backup location outside the checkout. The local database administrator can read every tenant, so protect the entire dump. With the destination selected, the command is `docker compose exec -T -u postgres postgres pg_dump -U postgres -Fc governed_app > "$BACKUP_DIR/governed_app.dump"`. Check that it succeeded and use a fresh destination for each backup.
3. Securely back up the matching `.env`, the complete secrets directory and the application version. Protect key material separately from the dump. Keep the directory private (mode 0700). Preserve all versions in `DATA_KEYS`, the original `LOOKUP_KEY`, and the database and AI credentials. Keep backups out of Git and Docker build contexts.

## Rehearse a restore

1. Use a disposable checkout of the recorded version and a **new Compose project and volume**. Verify the destination is empty. Keep the original data and backups untouched. Restore the matching configuration and secrets before starting PostgreSQL. Point `SECRETS_DIR` at the restored copy and use the local mock.
2. Run `./deploy/scripts/bootstrap_dev.sh` to prepare an empty database with the original roles. Restore before applying migrations. Run `docker compose exec -T -u postgres postgres pg_restore -U postgres --exit-on-error -d governed_app < "$BACKUP_DIR/governed_app.dump"`.
3. Follow the [quickstart](../README.md#persistent-development-setup) in the disposable checkout. Sign in, open the original note and verify its text. Stop the stack with `docker compose --profile dev-ai down`, rerun the quickstart and read the note again. Keep the volume during this test.

If the keys are missing, preserve the volume and look for the matching backup. A database password reset alone cannot decrypt records. Key rotation requires a separate migration and a verified recovery path for older backups.
