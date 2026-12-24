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
| `pipeline.py` | Style B AI pipeline DSL: `DeterministicStep` (supports short-circuit `Veto`), `AIStep`, `HumanCheckpoint` (`PREVIEW_BEFORE_SEND` restricted strictly to `{prompt_key}`, `DRAFT_APPROVAL`), `Pipeline`, `PipelineRunner` (signs monotonically narrowed `allowed_backends`), zero-PII `ExecutionTrace`. |
| `spec.py` | `AppSpec`, `validate_spec`, `assert_valid_spec` (startup checks: `MANAGED` isolation, secret-column blocking, post-preview `DeterministicStep` re-scrubber requirement, guardian post-AI deterministic/human gate, post-AI `DRAFT_APPROVAL` checkpoint). |
| `conformance.py` | `run_conformance_suite`, `assert_conforms` (10 automated security, custom-lattice, and canary-PII checks). |

---

## 2. `governed_core` (`packages/core/`)

Backend-only multi-tenant platform. Never imports any edition; ships no UI. See also [`packages/core/README.md`](../packages/core/README.md).

### 2.1 Layered Import Rules (Enforced by AST Tests in `tests/core/test_core_invariants.py`)
- **Infrastructure tier:** `log_privacy`, `settings`, `crypto`, `regions`, `catalogue`, `db`, `tokens`, `limits`, `web`, `cookie_prefix`, `rules` — may import only Infrastructure + `governed_metamodel` + stdlib + declared deps.
- **Upper Core tier:** `schemas`, `registry`, `roles`, `deps`, `groups`, `ai`, `data_rights`, `search`, `app`.

### 2.2 Core Database Schema (`core_0004` — 12 tables)

| Table | Scope | RLS | Encrypted / Secret Columns | Notes & Indexes |
| --- | --- | --- | --- | --- |
| `groups` | `tenant` | `FORCE RLS` (`own_group`) | `name` (enc) | Workspace root |
| `members` | `tenant` | `FORCE RLS` | `display_name` (enc), `passphrase_hash` (secret, nullable) | `UNIQUE (group_id, username)` |
| `group_settings` | `tenant` | `FORCE RLS` | — | Per-workspace boolean switches |
| `activity_log` | `tenant` | `FORCE RLS` | `binding_hash` (secret) | Append-only for `app_runtime`, indexed by `idx_activity_history` and `idx_activity_request_event`. Regional pruning via `prune_activity_log(uuid, int)` after 30–3650 days. |
| `ai_consents` | `tenant` | `FORCE RLS` | — | `scope ~ '^[a-z][a-z0-9_]{0,63}$'`, `CHECK (NOT allow_non_regional OR granted)` |
| `trash` | `tenant` | `FORCE RLS` | `label` (enc), `payload` (enc bytes) | `idx_trash_group_deleted`, `idx_trash_group_purge`; 7d undo bin (`MAX_TRASH_ITEMS=200`, `MAX_TRASH_BYTES=100 MiB`) |
| `cleanup_status` | `system` | — | — | One aggregate result shared across workers, including the last successful sweep and failure counts |
| `tenant_index` | `system` | — | — | Zero-PII `group_id` directory for `clean_up_once()` sweeps |
| `sessions` | `system` | — | `token_hash` (secret) | `idx_sessions_expires_at`, `idx_sessions_group_member`; 7d abs / 24h idle |
| `export_tokens` | `system` | — | `token_hash` (secret) | `idx_export_tokens_expires`; 5m single-use download tokens |
| `lockouts` | `system` | — | `key_hash` (secret) | `idx_lockouts_updated_at`; exponential auth backoff (`60s`–`3600s`) |
| `rate_windows` | `system` | — | `key_hash` (secret) | `idx_rate_windows_started_at`; atomic fixed-window counters |

### 2.3 Core HTTP API (`/api/v1/*`, ASGI body cap `128 KiB`, CSRF header `X-Requested-With: governed-app`)

| Method | Path | Gate / Limit | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | Health check (`{"status": "ok"}`). |
| `GET` | `/health/cleanup` | Public | [Cleanup freshness and failure counts](operations.md#monitor-cleanup). HTTP 503 until a successful sweep, on failure or after two hours without success. |
| `GET` | `/api/v1/privacy` | Public | Live privacy table disclosure straight from `Catalogue`. |
| `POST` | `/api/v1/groups` | Optional `APP_GROUP_CREATE_ALLOW_CIDRS` / 10/hr IP | Create workspace + owner + start session (`201`). |
| `POST` | `/api/v1/session` | Public / pre-auth lockout + 30/10m IP & acct | Sign in with `scrypt2` passphrase (dummy-hash timing equalized). |
| `DELETE` | `/api/v1/session` | Public | Sign out (`204`). |
| `GET` | `/api/v1/me` | `Me` | Caller profile, role category, permissions, switches, `edition.me_fields`. Notes includes `assistant_available` and `can_use_assistant`. |
| `GET` | `/api/v1/members` | `Me` (+ optional `edition.roster_permission`) | Active workspace members. |
| `POST` | `/api/v1/members` | `manage_members` / 30/m | Add non-owner member (`201`). |
| `DELETE` | `/api/v1/members/{id}` | `remove_members` | Soft-remove member, revoke sessions, export tokens & AI consents (`204`). |
| `POST` | `/api/v1/members/{id}/restore` | `undo_deletions` | Restore a member before the edition deadline, subject to `max_members` and `max_managed`. Workspace Notes allows one calendar month. The core default is seven days. |
| `PUT` | `/api/v1/settings` | `manage_settings` | Update edition-registered boolean feature switches. |
| `GET` / `PUT` | `/api/v1/me/ai-consent` | Non-managed / 30/m | Read or update personal consent. Only server-issued grants for the current policy count. Omit `policy_version` on PUT. |
| `GET` | `/api/v1/search` | `Me` / 60/m member, 120/m group | Permission-filtered decrypted search over `edition.search`. |
| `POST` / `GET` | `/api/v1/group/export` & `/download` | `export_data` + passphrase re-auth / 6/hr | [ZIP export](../editions/starter/README.md#reviewing-decisions-and-exporting-data) with `README.txt`, `data.json` and `manifest.json`. Set `scope=activity` on POST to omit the member directory and edition content. |
| `DELETE` | `/api/v1/group` | `delete_group` + passphrase re-auth | Permanently delete workspace (`204`). |
| `GET` / `POST` | `/api/v1/trash`, `/api/v1/trash/{id}/restore` | Non-managed, subject to `undo_deletions` and edition rules | List and restore seven-day trash. Only the author can list or restore a private note. |

---

## 3. Starter Edition (`editions/starter/`)

- **Roles:** `owner` (`OWNER`), `editor` (`MANAGER`), `managed` (`MANAGED`, read-only viewer of `shared` notes; zero core/write/AI permissions).
- **Schema** — `starter_0002` adds a positive integer `revision` to `notes`. `starter_0003` adds `idx_notes_group_owner`, blocks cascading note deletion from a member, and originally added a `consent_review_required` column. `starter_0004` stores [note consent history](../editions/starter/README.md#whose-consent-is-required) as encrypted JSON in a nullable `bytea` column. A null value blocks AI because earlier participation is unknown. `starter_0006` drops the unused `consent_review_required` column if present. Deleting the workspace still deletes all its notes.
- **[Member recovery](../editions/starter/README.md#member-recovery)** — The owner can inspect `recover_until`, `recoverable`, `team_notes` and `needs_reassignment` via `GET /api/v1/members/removed`. Use `POST /api/v1/members/{id}/reassign-notes` with `recipient_id` to transfer shared and restricted notes. The next successful hourly sweep after expiry deletes private notes even if team notes still need a new owner.
- **Routes:**
  - `GET /api/v1/notes`, `GET /api/v1/notes/{id}` (`Me`), `POST /api/v1/notes`, `PATCH/DELETE /api/v1/notes/{id}` (`manage_notes`, 30/m; atomic `MAX_NOTES_PER_GROUP=1000` lock on create and trash restore).
  - Every note includes `revision`. `PATCH` requires this integer and checks it under the same transaction as authorization. The owner must supply the last-seen revision as a query parameter for deletion, e.g. `DELETE /api/v1/notes/{id}?revision=3`. A stale revision returns HTTP 409 and a missing revision returns HTTP 422. See [conflict handling](../editions/starter/README.md#saving-notes-and-resolving-conflicts). The list response includes `max_note_chars`. To link a draft save to its generation, send the execute response’s `request_id` as `draft_request_id` with the edited body and revision.
  - `POST /api/v1/notes/{id}/assistant/actions/preview` returns the editable text, revision, prompt limits, destinations, selected backend, warnings, `preview_ref` and `expires_at`. An invalid prompt gets no usable reference. The `starter_0005` migration adds the tenant-scoped `ai_previews` table. Preview makes no model request. Limit 60 preview attempts per minute per member.
  - `POST /api/v1/notes/{id}/assistant/actions/execute` requires [explicit send approval](../editions/starter/README.md#reviewing-an-ai-request), the single-use reference, exact text, revision and destination. Missing fields return HTTP 422. A stale or consumed reference returns HTTP 409. Access or consent denial can return HTTP 403 and an unavailable backend can return HTTP 503. Generation leaves the note unchanged. Limit 20 execution attempts per hour per member and 40 approved dispatches per hour per workspace.
  - The member limits count valid requests from permitted roles that reach the assistant handlers, including consent denials and stale approvals. A denial consumes no workspace dispatch quota. A provider failure after authorization still counts toward that quota. A limit returns HTTP 429 with `Retry-After`.

---

## 4. `services/ai` & `services/ai-proxy`

See [AI availability and cleanup health](operations.md) for liveness, readiness and restart behavior.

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
| `AI_LOCAL_QUALITY` | `standard` | Local tier declared on both services. Workspace Notes requires `baseline`. |
| `AI_REGIONAL_DEPLOYMENT` / `AI_REGIONAL_APPROVAL` | Required for real regional routes | [Operator-approved region, deployment, HTTPS endpoint and model](ai-destinations.md). |
| `AI_LOCAL_SERVER_URL` / `AI_LOCAL_MODEL` | Empty / `local-model` | Optional `LOCAL_SERVER` OpenAI-compatible endpoint. |
| `AI_EGRESS_PROXY_URL` / `AI_REGIONAL_MODEL` | Empty / `demo-model` | `REGIONAL_CLOUD` proxy endpoint (`http://ai-proxy:8080` or `http://mock-llm:8080`). |
| `AI_NON_REGIONAL_PROXY_URL` / `AI_NON_REGIONAL_MODEL` | Empty / `frontier-model` | Optional `NON_REGIONAL_CLOUD` proxy endpoint. |
| `AI_MONTHLY_REQUEST_CAP` / `AI_BUDGET_DISABLED` | `10000` / `false` | [Per-process UTC monthly cap](operations.md#budget-and-replay-limits), reset on restart. Zero removes the cap. Set `AI_BUDGET_DISABLED=1` and recreate the service to block new dispatches. |
| `AI_MAX_BODY_BYTES` / `AI_MAX_CONNECTIONS` / `AI_MAX_CLOCK_SKEW` | `65536` / `32` / `10` | Envelope size cap, concurrency semaphore, and replay clock-skew window. |

### `services/ai-proxy`
| Variable | Default / Required | Purpose |
| --- | --- | --- |
| `UPSTREAM_API_KEY_FILE` | Required (`/run/secrets/ai_provider_key`) | Mounted secret file injected via `awk` as `Authorization: Bearer ...`. |
| `UPSTREAM_HOST` | Required | Exact upstream provider hostname (must appear in `ALLOWED_UPSTREAM_HOSTS`). |
| `ALLOWED_UPSTREAM_HOSTS` | Required | Comma-separated allowlist of permitted upstream hosts. |
| `LISTEN_PORT` | `8080` | Internal HTTP listener port on `ai_egress_internal`. |
