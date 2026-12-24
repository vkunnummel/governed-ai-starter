# Functionalities & Capabilities Catalog

Complete inventory of what **`governed-ai-starter`** provides out of the box across multi-tenancy, security, encryption, data rights, governed server-proxied AI, edition extensibility, and operations.

---

## 1. Multi-Tenant Isolation & Database Hardening

- **PostgreSQL 18 `ENABLE + FORCE ROW LEVEL SECURITY`:** Every tenant-scoped table (`groups`, `members`, `group_settings`, `activity_log`, `ai_consents`, `trash`, plus edition tenant tables like `notes`) enforces `FORCE RLS` bound to transaction-local `app.group_id` via `public.app_can_see(group_id)`.
- **Dual-role privilege separation:**
  - `app_owner` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT`) runs only in the one-shot `migrate` container (`MIGRATION_DATABASE_URL`).
  - `app_runtime` (`NOBYPASSRLS`, `statement_timeout=10s`, `idle_in_transaction_session_timeout=30s`) runs the web app with explicit table grants and append-only (`SELECT, INSERT`) access to `activity_log`.
- **Fail-closed startup checks (`db.check_safe_to_run`):** Refuses to boot if `MIGRATION_DATABASE_URL` is present in the app environment, if `current_user` holds elevated PG flags or table ownership, if any catalogued tenant table lacks `FORCE RLS` + policy, or if any **uncatalogued rogue table** exists in `public`.
- **Connection scoping invariant:** `db.connect(group_id)` sets transaction-local `app.group_id` and raises `RuntimeError` on any attempt to re-scope an already-bound connection to a different tenant.
- **Forward-only Alembic migrations** — Separate core (`core_0001` → `core_0002` → `core_0003` → `core_0004`) and edition (`starter_0001` → `starter_0002` → `starter_0003` → `starter_0004` → `starter_0005` → `starter_0006`) migration chains.

---

## 2. Application-Layer Encryption & Secret Management

- **Versioned AES-256-GCM + AAD (`governed_core.crypto`):** Every encrypted column (`text`, `json`, `bytes`) is sealed with a 12-byte random nonce and Associated Authenticated Data (`<table>.<column>|<group_uuid>|<row_uuid>`), preventing cross-row, cross-column, and cross-tenant ciphertext transplantation.
- **Zero-downtime key rotation (`DATA_KEYS`):** Accepts comma-separated `<id>:<base64url-32-bytes>` entries (`id` 1–255). The first key seals new ciphertexts; all listed keys remain active for decryption.
- **Key separation (`LOOKUP_KEY`):** Dedicated 32-byte key (verified distinct from every key in `DATA_KEYS`) deriving HMAC-SHA256 lookup digests (lockouts, rate limits) and the domain-separated `scrypt2` passphrase pepper.
- **Fail-closed `SECRET_FILES` loader (`governed_metamodel.secret_files`):** Shared across `app`, `migrate`, and `services/ai`; parses mounted `/run/secrets/*` files without echoing secret values on syntax errors.

---

## 3. Identity, Roles, Sessions & Web Security

- **Decoupled authentication seam (Seam A):** Built-in `scrypt2` passphrase authentication (`N=32768, r=8, p=1`, dummy-hash timing equalization against username enumeration, strict parameter bounds against DoS) is cleanly separated from session cookies (`deps.start_session`) and can be disabled (`passphrase_auth_enabled=False`) for external OIDC/SAML or shared-device PIN adapters.
- **Hardened session cookies:** High-entropy 256-bit random tokens stored as SHA-256 hashes, 7-day absolute TTL + 24-hour idle timeout, durable deletion & cookie clearing on expiry, automatic replacement of incoming session cookies on sign-in, configurable `SameSite` (`strict` default, `lax` opt-in), and ASGI `CookiePrefixes` middleware enforcing `__Host-app_*` over HTTPS with strict semicolon attribute validation and duplicate cookie stripping.
- **Category-driven RBAC:** Four M2 categories (`OWNER`, `MANAGER`, `MANAGED`, `PARTICIPANT`), configurable `owner_only_permissions` (`delete_group` always owner-only), optional `roster_permission` on `GET /api/v1/members`, and atomic `FOR UPDATE` enforcement of `max_members` / `max_managed` caps on both `add_member` and `restore_member`.
- **Brute-force & abuse protection:** PostgreSQL-backed pre-auth exponential lockouts (`5` failures → `60s` doubling up to `3600s`) serialized via upsert-before-`FOR UPDATE`, plus atomic fixed-window rate limits across workspace creation, sign-in (IP + account), member creation, search, consents, exports, notes writes, and AI calls.
- **Edge & ASGI hardening:** `TrustedHostMiddleware` (wildcards rejected), fail-closed right-to-left `X-Forwarded-For` parsing (`resolve_client_ip`), pure ASGI request-body cap (`APP_MAX_BODY_BYTES`, default `128 KiB` → `413`), CSRF custom header (`X-Requested-With: governed-app`) on `/api/*` writes, universal security headers (`CSP`, `nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, `HSTS`, `Cache-Control: no-store`) on *every* response including early `403`/`413`/`500`, query-string stripping on uvicorn access logs (`HideQueryStrings`), and symlink-free static client directory validation.

---

## 4. Data Rights, Transparency & Automated Retention

- **Live `/api/v1/privacy` catalog:** Dynamically generated from `catalogue.TABLES`, exposing every table's scope, purpose, encrypted columns, exportability, and retention period.
- **[Activity and workspace exports](../editions/starter/README.md#reviewing-decisions-and-exporting-data)** require `export_data`, passphrase confirmation and a single-use five-minute cookie. Each process permits four simultaneous exports and one per workspace. The server takes one repeatable-read snapshot and pages through every eligible event. The ZIP includes a manifest with scope, counts and date range. Only a successful build produces a `data_exported` event.
- **7-Day Encrypted Undo Trash:** Deleted edition records are sealed with bytea-safe JSON encoding into `trash` under `MAX_TRASH_ITEMS` (200) and `MAX_TRASH_BYTES` (100 MiB) budgets. Restoration runs inside a SQL `SAVEPOINT`, filters columns against live `pg_attribute` to tolerate schema evolution, invokes optional edition `TrashKind.prepare` hooks (e.g., workspace item cap checks), and returns `409 cannot_restore` on conflicts.
- **Permanent Workspace Deletion:** Requires `delete_group` permission + passphrase step-up confirmation, cascades cleanly across all tenant tables, and immediately revokes sessions and export tokens.
- **[Member recovery](../editions/starter/README.md#member-recovery)** — Workspace Notes allows one calendar month in UTC to restore a removed member. After expiry, cleanup permanently deletes private notes and keeps shared and restricted notes for explicit transfer. The ordinary seven-day trash policy is separate. Only the author can list or restore a private note, including older trash entries.
- **Serialized background maintenance (`clean_up_once`)** — PostgreSQL advisory locks coordinate workers. An hourly sweep clears expired sessions, export tokens, lockouts and rate windows. For each tenant, it purges expired trash and eligible members under `FORCE RLS`, prunes the activity log and runs edition retention hooks. A failed workspace rolls back independently. [Cleanup health](operations.md#monitor-cleanup) reports aggregate failures and last success.

---

## 5. Governed Server-Proxied AI

- **Two-lock activation & revocable consents:** Off by default. Requires workspace feature switch (`group_settings`) **and** explicit personal consent (`GET/PUT /api/v1/me/ai-consent`) across dynamically derived edition consent scopes. Revoking consent or removing a member takes effect immediately.
- **Authoritative DataContext resolution (Seam B):** `governed_core.ai.resolver` derives subjects and sensitivity from `TableSpec` metadata under `FORCE RLS` and monotonically unions optional `edition.resolve_entity` hooks (table defaults and hooks can never drop catalogue owners/subjects or downgrade sensitivity below Core's subject-derived floor, and tenant tables cannot use `external`). Any `MANAGED` or unknown subject escalates effective sensitivity to `edition.lattice_levels.restricted`.
- **[Workspace Notes consent history](../editions/starter/README.md#whose-consent-is-required)** — Each revision retains prior participants and sensitivity levels. Preview and execution require fresh checks against active membership and current grants. A missing participant or unknown history blocks AI for that note.
- **Three server-proxied backend tiers:**
  - `LOCAL_SERVER` (`local_vllm`, `AI_LOCAL_SERVER_ENABLED=1` / `AI_LOCAL_SERVER_URL`) — `KeyHolder.NONE`, privacy rank 4.
  - `REGIONAL_CLOUD` (`regional_<region>`, `AI_EGRESS_PROXY_URL`) — `KeyHolder.EGRESS_PROXY`, privacy rank 3.
  - `NON_REGIONAL_CLOUD` (`non_regional_cloud`, `AI_NON_REGIONAL_ENABLED=1` / `AI_NON_REGIONAL_PROXY_URL`) — `KeyHolder.EGRESS_PROXY`, privacy rank 1, requires unanimous `allow_non_regional` consent and never receives floor-locked sensitivity levels.
- **Two-step `ASSISTANT` workflow (`preview` → `execute` → human save):**
  - `POST .../preview` (60/min) applies known-name redaction and returns a five-minute [preview reference](../editions/starter/README.md#reviewing-an-ai-request) for eligible requests. Repeating preview after an edit shows the final text and destination without contacting a model.
  - `POST .../execute` (20/hr per member, 40/hr per workspace) requires explicit approval, rechecks permission and consent, matches the final text and destination, then consumes the reference before dispatch. The user can edit the returned draft and save it against the original revision.
- **External-only `GUARDIAN` support:** First-class support for `Authority.ADVISORY` / `DETERMINISTIC` screening pipelines with `external_only=True`, zero internal `FieldRef`s, deterministic `Veto` short-circuiting before any AI call, and a mandatory post-AI `DeterministicStep` or required `DRAFT_APPROVAL` checkpoint.
- **Stateless AI runtime (`services/ai`) + credential-isolated proxy (`services/ai-proxy`):**
  - `services/ai` refuses startup if any provider API key env var is set, verifies HMAC + TTL + clock skew + `ReplayCache` (10,000 entries) + `MonthlyBudgetTracker`, wraps input in `<untrusted_input>`, and runs a fixpoint HTML/URL sanitizer (preserving numeric inequalities like `< 3.5` and `> 180`) at depth ≤ 16.
  - `services/ai-proxy` (non-root nginx) injects `Authorization: Bearer` from `UPSTREAM_API_KEY_FILE` via `awk`, pins `UPSTREAM_HOST` ∈ `ALLOWED_UPSTREAM_HOSTS`, strips incoming headers, rejects query strings, pins `/v1/chat/completions`, and enforces verified TLSv1.2+.
- **[AI availability](operations.md)** — Compose checks process liveness. Readiness reports HTTP 503 if disabled, out of budget or missing healthy adapters. Each process loses its budget count and replay history on restart.
- **Zero-key local development (`--profile dev-ai`):** Ships with `server.mock_upstream` so contributors can test the entire real HTTP + HMAC + sanitizer + draft workflow locally without any external API key.

---

## 6. Edition Extensibility Hooks (`governed_core.registry.Edition`)

An edition registers a single immutable `Edition` dataclass validated fail-closed by pure `registry.problems()` at startup:
- `roles`, `permissions`, `owner_only_permissions`, `roster_permission`, `passphrase_auth_enabled`, `limits`
- `lattice`, `lattice_levels` (`LatticeLevels`, ordered `external < personal <= shared <= restricted`), `regions` (custom named regions with 30–3650d audit retention, custom `floor_locked_levels`, multi-region `allowed_regions`; built-in core regions cannot be overridden), optional `backends` factory
- `tables` (`scope="tenant"` or `scope="system"`), `routers`, `switches`, `trash_kinds`, `export`, `search`, `me_fields`, `resolve_entity`, `retention`, `headers` (`frame_src`, `connect_src`, `img_src`, `font_src`, `allow_self`), `ai_capabilities`, `ai_pipelines`
- `member_recovery_months` overrides the default seven days. `prepare_member_purge` runs in the same transaction with expired members locked and returns the IDs to retain. `TrashKind.can_access` checks the original snapshot before showing a label or restoring a record.

---

## 7. Starter Reference Edition (`editions/starter`) & DevSecOps

- **Workspace Notes Edition:** Encrypted `notes` CRUD (`title`, `body`, `tags` encrypted; `private`/`shared`/`restricted` visibility), decrypted search, 7-day trash with atomic `MAX_NOTES_PER_GROUP` cap on create and restore, `"Suggest action items"` Style B AI pipeline, and a zero-build CSP-strict smoke client (no `innerHTML`, no inline scripts, create workspace + sign-in + note CRUD + AI preview/execute/approve).
- **Hardened Docker Compose (`docker-compose.yml`):** Non-root containers, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, memory & PID limits, `127.0.0.1` local bind default, 5 isolated Docker networks (`edge`, `db_internal`, `ai_internal`, `ai_egress_internal`, `ai_egress_wan`), and 5 profiles (`default`, `migrate`, `dev-ai`, `ai`, `edge`).
- **Automated CI (`ci.yml`):** Live PostgreSQL 18 role bootstrap + dual-branch Alembic migration, `ruff`, full `pytest` + `assert_conforms()` battery, `bandit`, `pip-audit` (root + AI service), and 3-image Docker build + packaged `alembic heads` smoke check.
