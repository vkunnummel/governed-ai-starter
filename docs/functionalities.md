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
- **Dual-branch forward-only Alembic migrations:** Separate `core` (`core_0001`) and edition (`starter_0001`, `depends_on="core_0001"`) migration chains packaged directly inside `governed_core:migrations`.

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
- **2-Step GDPR ZIP Export:** Protected by `export_data` permission, passphrase step-up re-authentication (`ConfirmPassphraseIn`), rate limiting (`6/hr`), single-use short-lived `export_tokens` cookie (`5m`), and bounded concurrency (max 4 global, 1 per workspace). Outputs an open, decrypted ZIP (`README.txt` + `data.json`) including workspace metadata, members, feature switches, caller AI consents, `activity_log`, and all registered edition export scopes.
- **7-Day Encrypted Undo Trash:** Deleted edition records are sealed with bytea-safe JSON encoding into `trash` under `MAX_TRASH_ITEMS` (200) and `MAX_TRASH_BYTES` (100 MiB) budgets. Restoration runs inside a SQL `SAVEPOINT`, filters columns against live `pg_attribute` to tolerate schema evolution, invokes optional edition `TrashKind.prepare` hooks (e.g., workspace item cap checks), and returns `409 cannot_restore` on conflicts.
- **Permanent Workspace Deletion:** Requires `delete_group` permission + passphrase step-up confirmation, cascades cleanly across all tenant tables, and immediately revokes sessions and export tokens.
- **Serialized Background Maintenance (`clean_up_once`):** Coordinated across workers via PostgreSQL session advisory locks (`pg_try_advisory_lock`). Purges expired/idle `sessions`, expired `export_tokens`, stale `lockouts` and `rate_windows`, then iterates `tenant_index` to run per-tenant `FORCE RLS` purges of expired `trash`, 7-day soft-removed `members`, `SECURITY DEFINER prune_activity_log(group_id, keep_days)`, and edition `retention` hooks.

---

## 5. Governed Server-Proxied AI

- **Two-lock activation & revocable consents:** Off by default. Requires workspace feature switch (`group_settings`) **and** explicit personal consent (`GET/PUT /api/v1/me/ai-consent`) across dynamically derived edition consent scopes. Revoking consent or removing a member takes effect immediately.
- **Authoritative DataContext resolution (Seam B):** `governed_core.ai.resolver` derives subjects and sensitivity from `TableSpec` metadata under `FORCE RLS` and monotonically unions optional `edition.resolve_entity` hooks (hooks can never drop catalogue owners/subjects or downgrade tenant rows to `external`). Any `MANAGED` or unknown subject escalates effective sensitivity to `edition.lattice_levels.restricted`.
- **Three server-proxied backend tiers:**
  - `LOCAL_SERVER` (`local_vllm`, `AI_LOCAL_SERVER_ENABLED=1` / `AI_LOCAL_SERVER_URL`) — `KeyHolder.NONE`, privacy rank 4.
  - `REGIONAL_CLOUD` (`regional_<region>`, `AI_EGRESS_PROXY_URL`) — `KeyHolder.EGRESS_PROXY`, privacy rank 3.
  - `NON_REGIONAL_CLOUD` (`non_regional_cloud`, `AI_NON_REGIONAL_ENABLED=1` / `AI_NON_REGIONAL_PROXY_URL`) — `KeyHolder.EGRESS_PROXY`, privacy rank 1, requires unanimous `allow_non_regional` consent and never receives floor-locked sensitivity levels.
- **Two-step `ASSISTANT` workflow (`preview` → `execute` → human save):**
  - `POST .../preview` (`60/min`) runs deterministic pre-scrubbing (`[MEMBER]` / `[WORKSPACE]`) and policy solving with `_PreviewForbiddenExecutor` (structurally incapable of outbound HTTP).
  - `POST .../execute` (`20/hr` member, `40/hr` workspace — checking member quota and policy *before* burning workspace quota) re-scrubs any human-edited `prompt_text`, signs the narrowed `SignedEnvelope`, invokes `services/ai`, validates `StrictModel`, and returns an editable draft with **zero DB writes**.
- **External-only `GUARDIAN` support:** First-class support for `Authority.ADVISORY` / `DETERMINISTIC` screening pipelines with `external_only=True`, zero internal `FieldRef`s, and deterministic `Veto` short-circuiting before any AI call.
- **Stateless AI runtime (`services/ai`) + credential-isolated proxy (`services/ai-proxy`):**
  - `services/ai` refuses startup if any provider API key env var is set, verifies HMAC + TTL + clock skew + `ReplayCache` (10,000 entries) + `MonthlyBudgetTracker`, wraps input in `<untrusted_input>`, and runs a fixpoint HTML/URL sanitizer (preserving numeric inequalities like `< 3.5` and `> 180`) at depth ≤ 16.
  - `services/ai-proxy` (non-root nginx) injects `Authorization: Bearer` from `UPSTREAM_API_KEY_FILE` via `awk`, pins `UPSTREAM_HOST` ∈ `ALLOWED_UPSTREAM_HOSTS`, strips incoming headers, rejects query strings, pins `/v1/chat/completions`, and enforces verified TLSv1.2+.
- **Zero-key local development (`--profile dev-ai`):** Ships with `server.mock_upstream` so contributors can test the entire real HTTP + HMAC + sanitizer + draft workflow locally without any external API key.

---

## 6. Edition Extensibility Hooks (`governed_core.registry.Edition`)

An edition registers a single immutable `Edition` dataclass validated fail-closed by pure `registry.problems()` at startup:
- `roles`, `permissions`, `owner_only_permissions`, `roster_permission`, `passphrase_auth_enabled`, `limits`
- `lattice`, `lattice_levels` (`LatticeLevels`), `regions` (30–3650d audit retention, custom `floor_locked_levels`, multi-region `allowed_regions`), optional `backends` factory
- `tables` (`scope="tenant"` or `scope="system"`), `routers`, `switches`, `trash_kinds`, `export`, `search`, `me_fields`, `resolve_entity`, `retention`, `headers` (`frame_src`, `connect_src`, `img_src`, `font_src`, `allow_self`), `ai_capabilities`, `ai_pipelines`

---

## 7. Starter Reference Edition (`editions/starter`) & DevSecOps

- **Workspace Notes Edition:** Encrypted `notes` CRUD (`title`, `body`, `tags` encrypted; `private`/`shared`/`restricted` visibility), decrypted search, 7-day trash with atomic `MAX_NOTES_PER_GROUP` cap on create and restore, `"Suggest action items"` Style B AI pipeline, and a zero-build CSP-strict smoke client (no `innerHTML`, no inline scripts, create workspace + sign-in + note CRUD + AI preview/execute/approve).
- **Hardened Docker Compose (`docker-compose.yml`):** Non-root containers, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, memory & PID limits, `127.0.0.1` local bind default, 5 isolated Docker networks (`edge`, `db_internal`, `ai_internal`, `ai_egress_internal`, `ai_egress_wan`), and 5 profiles (`default`, `migrate`, `dev-ai`, `ai`, `edge`).
- **Automated CI (`ci.yml`):** Live PostgreSQL 18 role bootstrap + dual-branch Alembic migration, `ruff`, full `pytest` + `assert_conforms()` battery, `bandit`, `pip-audit` (root + AI service), and 3-image Docker build + packaged `alembic heads` smoke check.
