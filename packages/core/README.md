# `governed-core` (`packages/core/`)

Backend-only multi-tenant **FastAPI + PostgreSQL 18 + Alembic** platform implementing the `governed_metamodel` contracts.

`governed_core` never imports any domain edition and ships no UI. Instead, editions register a single immutable `Edition` object via `create_app(settings, edition)`.

---

## Layered Architecture (Enforced by AST Tests)

- **Infrastructure Tier** (imports only Infrastructure, `governed_metamodel`, stdlib, and declared libraries):
  - `settings.py` — fail-closed env validation (`APP_ALLOWED_HOSTS`, `APP_COOKIE_SAMESITE`, `APP_MAX_BODY_BYTES`, CIDRs).
  - `crypto.py` — rotatable AES-256-GCM + AAD (`DATA_KEYS`), distinct `LOOKUP_KEY` for HMAC digests and `scrypt2` pepper.
  - `catalogue.py` — 12 active core `TableSpec` entries (6 `FORCE RLS` tenant tables + 6 system tables) and pure `compose_catalogue()`.
  - `db.py` — `psycopg_pool.ConnectionPool` (`autocommit=True`, UTC), transaction-local `app.group_id` scoping, startup `check_safe_to_run()` (least-privilege role, `FORCE RLS`, rogue-table check), and `seal`/`unseal_row`.
  - `regions/` — pluggable `Region` presets (`strict_default`, `eu_example`, `multi_region`) with lattice-aware `floor_locked_levels` and 30–3650d audit retention.
  - `tokens.py`, `limits.py`, `rules.py`, `web.py`, `cookie_prefix.py`, `log_privacy.py`.
- **Upper Core Tier:**
  - `registry.py` & `roles.py` — declarative `Edition` contract, `LatticeLevels`, pure `registry.problems()`, and `to_metamodel_spec()`.
  - `deps.py` — decoupled session lifecycle (Seam A), `__Host-` cookies, idle/absolute timeouts, and `require(permission)` / `NonManaged` guards.
  - `groups/` — workspace creation, timing-equalized sign-in, member caps (`FOR UPDATE`), soft removal and edition-specific member recovery, feature switches.
  - `data_rights/` — live `/api/v1/privacy`, passphrase-reauthenticated 2-step [activity and workspace ZIP exports](../../editions/starter/README.md#reviewing-decisions-and-exporting-data) from a repeatable-read snapshot, encrypted 7-day undo `trash` (`SAVEPOINT` restore), and workspace deletion.
  - `ai/` — dynamic consent scopes (`ai/consents.py`), metadata + monotonic hook `DataContext` resolver (`ai/resolver.py`, Seam B), and server-proxied `run_preview` / `run_execute` + shared `httpx.Client` (`ai/runtime.py`).
  - `search/` — permission-filtered decrypted search over registered `SearchProvider`s.
  - `app.py` — FastAPI factory, pure ASGI body cap (`413`) + CSRF + universal security headers, symlink-free static client validation, and serialized per-tenant `clean_up_once()` sweeps via `tenant_index`. [Cleanup health](../../docs/operations.md#monitor-cleanup) reports the shared result.
  - `migrations/` — packaged `governed_core:migrations` Alembic environment (through `core_0004`).

---

## Testing

```bash
pytest tests/core/test_core_invariants.py
```

See [`docs/technical-reference.md`](../../docs/technical-reference.md) and [`docs/building-an-edition.md`](../../docs/building-an-edition.md).
