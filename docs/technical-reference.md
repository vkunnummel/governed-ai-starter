# Technical Reference (As-Built)

Complete reference for `governed_metamodel`, `governed_core`, `editions/starter`, `services/ai`, and `services/ai-proxy`.

---

## 1. `governed_metamodel` (`packages/metamodel/`)

Pure Python 3.12 library (`pydantic>=2.0,<3.0` only; zero web/DB/HTTP dependencies). See also [`packages/metamodel/README.md`](../packages/metamodel/README.md).

| Module | Key Symbols & Guarantees |
| --- | --- |
| `secret_files.py` | `IDENT_RE`, `validate_ident`, `SecretFileError`, `parse_secret_file`, `load_secret_files` (fail-closed `SECRET_FILES` loader shared by `governed_core` and `services/ai`). |
| `lattice.py` | `SensitivityLattice`, `default_lattice()` (`external < public < personal < shared < restricted`), `dominates`, `can_flow`, `join`, `join_all`, `upper_closure`, `top`. |
| `data.py` | `FieldRef`, `TableSpec`, `VALID_ENCRYPTED_KINDS` (`{"text", "json", "bytes"}`), `Catalogue` (`plain`, `encrypted`, `secret` columns; `secret` columns are structurally unreadable by AI). |
| `capabilities.py` | `StrictModel` (`extra="forbid", frozen=True`), `Authority` (`DETERMINISTIC`, `DRAFT`, `ADVISORY` — no autonomous write), `CapabilityRole` (`ASSISTANT`, `GUARDIAN`), `QualityTier` (`TINY < STANDARD < BASELINE`), `AICapability`. |
| `roles.py` | `RoleCategory` (`OWNER`, `MANAGER`, `MANAGED`, `PARTICIPANT`), `RoleSpec`, `JurisdictionFloor` (upward-closed `floor_locked_levels`, sovereign `allowed_regions`, monotonic `is_at_least_as_strict_as`). |
| `policy.py` | Server-only `BackendKind` (`LOCAL_SERVER`, `REGIONAL_CLOUD`, `NON_REGIONAL_CLOUD`), `KeyHolder` (`NONE`, `EGRESS_PROXY`), `BackendSpec`, `ConsentRecord` (fail-closed duplicate merge), `DataContext`, `compute_allowed_backends`, `select_backend` (privacy → cost → quality → id; never falls back outside `allowed_backends`). |
| `envelope.py` | `SignedEnvelope` (recursively frozen payload + `unfrozen_payload()`), `unfreeze_value`, `sign_envelope`, `verify_envelope` (dual-secret rotation, TTL ≤ 300s, clock-skew guard), `assert_backend_allowed`. |
| `pipeline.py` | Style B DSL: `DeterministicStep` (supports short-circuit `Veto`), `AIStep`, `HumanCheckpoint` (`PREVIEW_BEFORE_SEND` restricted strictly to `{prompt_key}`, `DRAFT_APPROVAL`), `Pipeline`, `PipelineRunner` (signs monotonically narrowed `allowed_backends`), zero-PII `ExecutionTrace`. |
| `spec.py` | `AppSpec`, `validate_spec`, `assert_valid_spec` (startup checks: `MANAGED` isolation, secret-column blocking, post-preview `DeterministicStep` re-scrubber requirement, guardian determinism, post-AI `DRAFT_APPROVAL` checkpoint). |
| `conformance.py` | `run_conformance_suite`, `assert_conforms` (10 automated security, custom-lattice, and canary-PII checks). |

---

## 2. `governed_core` (`packages/core/`)

Backend-only multi-tenant platform. Never imports any edition; ships no UI. See also [`packages/core/README.md`](../packages/core/README.md).

### 2.1 Layered Import Rules (Enforced by AST Tests in `tests/core/test_core_invariants.py`)
- **Infrastructure tier:** `log_privacy`, `settings`, `crypto`, `regions`, `catalogue`, `db`, `tokens`, `limits`, `web`, `cookie_prefix`, `rules` — may import only Infrastructure + `governed_metamodel` + stdlib + declared deps.
- **Upper Core tier:** `schemas`, `registry`, `roles`, `deps`, `groups`, `ai`, `data_rights`, `search`, `app`.

### 2.2 Core Database Schema (`core_0001` — 11 Active Tables, Zero Ghost Tables)

| Table | Scope | RLS | Encrypted / Secret Columns | Notes & Indexes |
| --- | --- | --- | --- | --- |
| `groups` | `tenant` | `FORCE RLS` (`own_group`) | `name` (enc) | Workspace root |
| `members` | `tenant` | `FORCE RLS` | `display_name` (enc), `passphrase_hash` (secret, nullable) | `UNIQUE (group_id, username)` |
| `group_settings` | `tenant` | `FORCE RLS` | — | Per-workspace boolean switches |
| `activity_log` | `tenant` | `FORCE RLS` | — | Append-only for `app_runtime`; `idx_activity_log_group_created`; pruned via `SECURITY DEFINER prune_activity_log(uuid, int)` (30–3650d) |
| `ai_consents` | `tenant` | `FORCE RLS` | — | `scope ~ '^[a-z][a-z0-9_]{0,63}$'`, `CHECK (NOT allow_non_regional OR granted)` |
| `trash` | `tenant` | `FORCE RLS` | `label` (enc), `payload` (enc bytes) | `idx_trash_group_deleted`, `idx_trash_group_purge`; 7d undo bin (`MAX_TRASH_ITEMS=200`, `MAX_TRASH_BYTES=100 MiB`) |
| `tenant_index` | `system` | — | — | Zero-PII `group_id` directory for `clean_up_once()` sweeps |
| `sessions` | `system` | — | `token_hash` (secret) | `idx_sessions_expires_at`, `idx_sessions_group_member`; 7d abs / 24h idle |
| `export_tokens` | `system` | — | `token_hash` (secret) | `idx_export_tokens_expires`; 5m single-use download tokens |
| `lockouts` | `system` | — | `key_hash` (secret) | `idx_lockouts_updated_at`; exponential auth backoff (`60s`–`3600s`) |
| `rate_windows` | `system` | — | `key_hash` (secret) | `idx_rate_windows_started_at`; atomic fixed-window counters |

### 2.3 Core HTTP API (`/api/v1/*`, ASGI body cap `128 KiB`, CSRF header `X-Requested-With: governed-app`)

| Method | Path | Gate / Limit | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Health check (`{"status": "ok"}`). |
| `GET` | `/api/v1/privacy` | Public | Live privacy table disclosure straight from `Catalogue`. |
| `POST` | `/api/v1/groups` | Optional `APP_GROUP_CREATE_ALLOW_CIDRS` / 10/hr IP | Create workspace + owner + start session (`201`). |
| `POST` | `/api/v1/session` | Public / pre-auth lockout + 30/10m IP & acct | Sign in with `scrypt2` passphrase (dummy-hash timing equalized). |
| `DELETE` | `/api/v1/session` | Public | Sign out (`204`). |
| `GET` | `/api/v1/me` | `Me` | Caller profile, role category, permissions, switches, `edition.me_fields`. |
| `GET` | `/api/v1/members` | `Me` (+ optional `edition.roster_permission`) | Active workspace members. |
| `POST` | `/api/v1/members` | `manage_members` / 30/m | Add non-owner member (`201`). |
| `DELETE` | `/api/v1/members/{id}` | `remove_members` | Soft-remove member, revoke sessions, export tokens & AI consents (`204`). |
| `POST` | `/api/v1/members/{id}/restore` | `undo_deletions` | Restore removed member within 7 days (enforces `max_members` & `max_managed`). |
| `PUT` | `/api/v1/settings` | `manage_settings` | Update edition-registered boolean feature switches. |
| `GET` / `PUT` | `/api/v1/me/ai-consent` | Non-managed / 30/m | Read / update personal consent across dynamic edition consent scopes. |
| `GET` | `/api/v1/search` | `Me` / 60/m member, 120/m group | Permission-filtered decrypted search over `edition.search`. |
| `POST` / `GET` | `/api/v1/group/export` & `/download` | `export_data` + passphrase re-auth / 6/hr | 2-step token-bound open ZIP export (`README.txt` + `data.json`, max 4 concurrent). |
| `DELETE` | `/api/v1/group` | `delete_group` + passphrase re-auth | Permanently delete workspace (`204`). |
| `GET` / `POST` | `/api/v1/trash`, `/trash/{id}/restore` | `undo_deletions` | List and restore encrypted 7-day trash items under SQL `SAVEPOINT`. |

---

## 3. Starter Edition (`editions/starter/`)

- **Roles:** `owner` (`OWNER`), `editor` (`MANAGER`), `managed` (`MANAGED`, read-only viewer of `shared` notes; zero core/write/AI permissions).
- **Schema (`starter_0001`):** 1 tenant table `notes` (`title`, `body`, `tags` encrypted; `visibility IN ('private', 'shared', 'restricted')`; `FORCE RLS`; `idx_notes_group_updated`).
- **Routes:**
  - `GET /api/v1/notes`, `GET /api/v1/notes/{id}` (`Me`), `POST /api/v1/notes`, `PATCH/DELETE /api/v1/notes/{id}` (`manage_notes`, 30/m; atomic `MAX_NOTES_PER_GROUP=1000` lock on create and trash restore).
  - `POST /api/v1/notes/{id}/assistant/actions/preview` (60/min; runs `scrub_member_names` + policy solver with `_PreviewForbiddenExecutor`).
  - `POST /api/v1/notes/{id}/assistant/actions/execute` (20/hr member, 40/hr workspace; runs `scrub_override_prompt` + HMAC envelope + `ActionItemsDraft` validation; zero DB writes).

---

## 4. `services/ai` & `services/ai-proxy`

- **`services/ai` (`:8003`):** `GET /health`, `GET /health/live`, `GET /health/ready`, `POST /v1/execute`. Refuses startup if any provider API key env var (`FORBIDDEN_KEY_ENV_VARS`) is set. Supports three distinct server backend slots (`AI_LOCAL_SERVER_URL`, `AI_EGRESS_PROXY_URL`, `AI_NON_REGIONAL_PROXY_URL`), enforces HMAC-SHA256 (`AI_SHARED_SECRET` + rotation `AI_SHARED_SECRET_PREVIOUS`), `ReplayCache` (10,000 entries), `MonthlyBudgetTracker`, `<untrusted_input>` delimiter isolation, and fixpoint HTML/URL output sanitization (`MAX_OUTPUT_DEPTH = 16`, preserving numeric comparisons like `< 3.5`).
- **`services/ai-proxy` (`:8080`):** `GET /health`, `POST /v1/chat/completions`. Requires explicit `UPSTREAM_HOST` ∈ `ALLOWED_UPSTREAM_HOSTS`, reads `UPSTREAM_API_KEY_FILE` inside `awk` (never in env/CLI), strips all incoming headers, rejects query strings, and enforces verified upstream TLSv1.2+.

---

## 5. Configuration & Environment Reference

### `app` (`governed_core`)
| Variable | Default / Required | Purpose |
| --- | --- | --- |
| `EDITION` | Required (`starter`) | Active edition slug. |
| `REGION` | `strict_default` | Active region preset (`strict_default`, `eu_example`, `multi_region`, or edition custom region). |
| `SECRET_FILES` | Optional | Comma-separated `/run/secrets/*` key=value files loaded before app creation. |
| `DATABASE_URL` | Required (in secret file) | Least-privilege `app_runtime` PostgreSQL DSN (`MIGRATION_DATABASE_URL` is forbidden in `app`). |
| `DATA_KEYS` | Required (in secret file) | Rotatable AES-256-GCM keys: `<id>:<base64url-32B>,...`. |
| `LOOKUP_KEY` | Required (in secret file) | Distinct 32-byte key for HMAC lookup digests & `scrypt2` pepper. |
| `APP_COOKIE_SECURE` | `0` (`1` in HTTPS prod) | Enables `Secure`, `HSTS`, and `__Host-` cookie prefix enforcement. |
| `APP_COOKIE_SAMESITE` | `strict` (`strict` \| `lax`) | Session & export cookie SameSite attribute (`lax` useful for external OIDC callbacks). |
| `APP_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Strict `TrustedHostMiddleware` allowlist (required when `APP_COOKIE_SECURE=1`; `*` rejected). |
| `APP_TRUSTED_PROXIES` | Empty | Comma-separated proxy IPs/CIDRs trusted for right-to-left `X-Forwarded-For` resolution. |
| `APP_GROUP_CREATE_ALLOW_CIDRS` | Empty (open) | Optional CIDR allowlist restricting `POST /api/v1/groups`. |
| `APP_MAX_BODY_BYTES` | `131072` (`4096`–`10485760`) | Pure ASGI request-body cap returning `413 payload_too_large`. |
| `APP_CSRF_HEADER_VALUE` | `governed-app` | Required `X-Requested-With` header value on `/api/*` writes. |
| `APP_CLIENT_DIR` | Optional (abs path) | Symlink-free static client directory (`index.html` + allowlisted web extensions). |
| `AI_SERVICE_URL` / `AI_SHARED_SECRET` | Optional | Enables server-proxied AI calls to `services/ai` (secret ≥ 16 bytes). |
| `AI_LOCAL_SERVER_ENABLED` / `AI_NON_REGIONAL_ENABLED` | `0` | Enables `local_vllm` / `non_regional_cloud` tiers in `default_backends()`. |

### `services/ai`
| Variable | Default / Required | Purpose |
| --- | --- | --- |
| `AI_SHARED_SECRET` | Required (≥ 16 bytes) | Primary HMAC-SHA256 verification secret. |
| `AI_SHARED_SECRET_PREVIOUS` | Optional | Secondary HMAC secret accepted during zero-downtime key rotation. |
| `AI_REGION` | `strict_default` | Region slug (`^[a-z][a-z0-9_]{0,31}$`) naming `regional_<region>`. |
| `AI_LOCAL_SERVER_URL` / `AI_LOCAL_MODEL` | Empty / `local-model` | Optional `LOCAL_SERVER` OpenAI-compatible endpoint. |
| `AI_EGRESS_PROXY_URL` / `AI_REGIONAL_MODEL` | Empty / `demo-model` | `REGIONAL_CLOUD` proxy endpoint (`http://ai-proxy:8080` or `http://mock-llm:8080`). |
| `AI_NON_REGIONAL_PROXY_URL` / `AI_NON_REGIONAL_MODEL` | Empty / `frontier-model` | Optional `NON_REGIONAL_CLOUD` proxy endpoint. |
| `AI_MONTHLY_REQUEST_CAP` / `AI_BUDGET_DISABLED` | `10000` / `false` | Hard monthly execution cap & emergency AI kill switch. |
| `AI_MAX_BODY_BYTES` / `AI_MAX_CONNECTIONS` / `AI_MAX_CLOCK_SKEW` | `65536` / `32` / `10` | Envelope size cap, concurrency semaphore, and replay clock-skew window. |

### `services/ai-proxy`
| Variable | Default / Required | Purpose |
| --- | --- | --- |
| `UPSTREAM_API_KEY_FILE` | Required (`/run/secrets/ai_provider_key`) | Mounted secret file injected via `awk` as `Authorization: Bearer ...`. |
| `UPSTREAM_HOST` | Required | Exact upstream provider hostname (must appear in `ALLOWED_UPSTREAM_HOSTS`). |
| `ALLOWED_UPSTREAM_HOSTS` | Required | Comma-separated allowlist of permitted upstream hosts. |
| `LISTEN_PORT` | `8080` | Internal HTTP listener port on `ai_egress_internal`. |
