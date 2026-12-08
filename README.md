# governed-ai-starter

An **Apache-2.0**, privacy-first, multi-tenant **FastAPI + PostgreSQL 18 + Alembic** application starter built around a **metamodel-governed, server-proxied AI architecture**.

Most AI starter kits optimize for giving language models broad tool access, direct database connections, and prompt-level safety reminders. **`governed-ai-starter`** takes the opposite approach: it makes **tenant isolation, explicit revocable consent, jurisdiction floors, credential isolation, PII scrubbing, and non-autonomous drafts structural invariants** enforced by types, join-semilattices, HMAC envelopes, container network walls, PostgreSQL `FORCE ROW LEVEL SECURITY`, and an automated CI conformance battery.

---

## Why a Metamodel-Governed AI Architecture?

| Governance Requirement | Typical AI Starter / Agent Kit | `governed-ai-starter` |
| --- | --- | --- |
| **Tenant isolation** | Application `WHERE tenant_id = ?` (one missed filter leaks data) | PostgreSQL 18 `ENABLE + FORCE ROW LEVEL SECURITY` bound to transaction-local `app.group_id` under least-privilege `app_runtime` (`NOBYPASSRLS`) |
| **Sensitive data classification** | Ad-hoc flags or prompt instructions | Mathematical `SensitivityLattice` join-semilattice (`join()` makes accidental downgrades structurally impossible) |
| **Jurisdiction & sovereignty** | Best-effort config flag | Upward-closed `JurisdictionFloor` locks `restricted`/`phi` data to `LOCAL_SERVER` or `REGIONAL_CLOUD` even under unanimous consent |
| **AI consent** | Implicit or workspace-only toggle | Off by default; requires **both** workspace switch **and** explicit revocable personal consent (unanimous across all co-subjects on shared data) |
| **Supervised / managed accounts** | Checked ad-hoc in handlers | `RoleCategory.MANAGED` is barred from AI at startup validation and runtime policy solving — even with forged consent |
| **Autonomous DB writes** | Agents call write tools directly | Unrepresentable in the type system: `ASSISTANT` = `Authority.DRAFT` only; `GUARDIAN` = `ADVISORY`/`DETERMINISTIC` (`external_only=True`) |
| **PII leakage to models** | Optional prompt reminder | Style B `Pipeline`: deterministic pre-scrub → human `PREVIEW_BEFORE_SEND` → **mandatory** deterministic re-scrub → `AIStep` → `DRAFT_APPROVAL` |
| **Provider API key blast radius** | Key in main web app env | Zero provider keys in `app` and `services/ai` (startup refuses if set); key lives solely in config-only nginx `services/ai-proxy` |
| **Verification in CI** | Unit tests on happy paths | Reusable `assert_conforms()` battery proves 10+ adversarial & canary-PII invariants on every pull request |

Read the full rationale and math in **[Metamodel Architecture & Advantages](docs/metamodel-architecture.md)** and the complete capability list in **[Functionalities & Capabilities](docs/functionalities.md)**.

---

## Key Functionalities Out of the Box

- **Multi-Tenant Platform Core (`governed_core`):** Workspaces, role-category RBAC (`OWNER`, `MANAGER`, `MANAGED`, `PARTICIPANT`), decoupled sessions (`__Host-` cookies, idle + absolute expiry), `scrypt2` passphrases with timing equalization and DoS bounds, pre-auth exponential lockouts, fixed-window rate limits, fail-closed `X-Forwarded-For` parsing, ASGI request-body cap (`128 KiB`), CSRF header enforcement, and strict CSP.
- **Encryption at Rest & One Declarative `Catalogue`:** Versioned rotatable AES-256-GCM (`DATA_KEYS`) with row/column/tenant AAD (`<table>.<column>|<group_uuid>|<row_uuid>`) and separate `LOOKUP_KEY`. Declaring each `TableSpec` once drives encryption, live `/api/v1/privacy`, GDPR ZIP export, 7-day encrypted undo trash, and AI secret-column blocking.
- **Data Rights & Lifecycle:** Public machine-readable `/api/v1/privacy`, passphrase-reauthenticated 2-step GDPR ZIP export (`README.txt` + `data.json` including `activity_log`), encrypted 7-day undo trash with schema-drift `SAVEPOINT` restoration, and serialized per-tenant background retention sweeps.
- **Three-Tier Server-Proxied Governed AI:**
  1. `LOCAL_SERVER` (`local_vllm`, `KeyHolder.NONE`, privacy rank 4) — on-premises / local cluster inference.
  2. `REGIONAL_CLOUD` (`regional_<region>`, `KeyHolder.EGRESS_PROXY`, privacy rank 3) — sovereign regional cloud provider behind `services/ai-proxy`.
  3. `NON_REGIONAL_CLOUD` (`non_regional_cloud`, `KeyHolder.EGRESS_PROXY`, privacy rank 1) — opt-in global tier requiring unanimous `allow_non_regional` consent and structurally blocked from floor-locked sensitivity levels.
- **Multi-Edition Modularity:** Swap `editions/starter` for your own regulated domain — custom sensitivity lattices (`LatticeLevels`), custom regions (30–3650d retention for GDPR or HIPAA), custom `OWNER` role names, delegated `MANAGER` permissions, external `PARTICIPANT` guest isolation, custom consent scopes, and optional `passphrase_auth_enabled=False` for external OIDC/SAML.

---

## Repository Layout

```text
governed-ai-starter/
├── packages/
│   ├── metamodel/        # governed_metamodel: pure M2 kernel + secret_files loader (Pydantic only)
│   └── core/             # governed_core: multi-tenant FastAPI + PG18 FORCE RLS + crypto + AI seam
├── editions/
│   └── starter/          # Reference M1 edition ("Workspace Notes" + Suggest Action Items AI draft)
├── services/
│   ├── ai/               # Stateless HMAC-verified server-proxied AI runtime (+ local dev mock LLM)
│   └── ai-proxy/         # Config-only credential-injecting non-root nginx egress proxy
├── deploy/               # Caddyfile, env.example, DB role SQL, bootstrap & check scripts
├── docs/                 # Overview, Metamodel Architecture, Functionalities, Visual Blueprint, Guides
├── tests/                # Metamodel, AI runtime, core invariants, Starter/Clinical/B2B conformance, clean-room
├── Dockerfile
├── docker-compose.yml    # Profiles: default, migrate, dev-ai (zero API key!), ai (real provider), edge
└── alembic.ini           # Dual forward-only chains: core_0001 + starter_0001
```

Component READMEs:
- [`packages/metamodel/README.md`](packages/metamodel/README.md) — M2 metamodel kernel & conformance suite
- [`packages/core/README.md`](packages/core/README.md) — Multi-tenant FastAPI + PostgreSQL 18 core platform
- [`editions/starter/README.md`](editions/starter/README.md) — Reference "Workspace Notes" edition & smoke client
- [`services/ai/README.md`](services/ai/README.md) — Stateless HMAC-verified AI runtime & local `mock-llm`
- [`services/ai-proxy/README.md`](services/ai-proxy/README.md) — Config-only credential-injecting nginx egress proxy

---

## 60-Second Quickstart (Zero API Key Required)

Run the entire stack — PostgreSQL 18 `FORCE RLS`, AES-256-GCM encryption, and the full governed AI flow (`Preview → HMAC SignedEnvelope → ai → mock-llm → Draft Approval`) — locally with no external API key:

```bash
# 1. Generate local dev secrets in ./.secrets and copy env template
./deploy/scripts/init_dev.sh
cp deploy/env.example .env

# Enable the zero-key local mock LLM profile in .env
printf '\nAI_SERVICE_URL=http://ai:8003\nAI_EGRESS_PROXY_URL=http://mock-llm:8080\n' >> .env

# 2. Start PostgreSQL and bootstrap least-privilege roles via stdin (no passwords on CLI/ps)
docker compose up -d postgres
{
  printf "\\set owner_password '%s'\n" "$(sed -n 's|.*://app_owner:\([^@]*\)@.*|\1|p' .secrets/owner.env)"
  printf "\\set app_password '%s'\n" "$(sed -n 's|.*://app_runtime:\([^@]*\)@.*|\1|p' .secrets/app.env)"
  cat deploy/scripts/database_roles.sql
} | docker compose exec -T -u postgres postgres psql -U postgres

# 3. Build, run dual-branch Alembic migrations, and start App + AI + Mock LLM
docker compose --profile dev-ai build
docker compose --profile migrate run --rm migrate
docker compose --profile dev-ai up -d
```

Open `http://127.0.0.1:8000`:
1. Create a workspace and add an encrypted note (try putting your own name in the note body).
2. Toggle **Workspace AI** and **My consent** ON.
3. Click **Suggest action items** — inspect the scrubbed preview (`[MEMBER]` / `[WORKSPACE]`), click **Generate draft**, and explicitly approve appending the draft to your note.

### Switching to a Real OpenAI-Compatible Provider

1. Paste your provider API key into `.secrets/ai_provider_key`.
2. In `.env`, set:
   ```bash
   AI_SERVICE_URL=http://ai:8003
   AI_EGRESS_PROXY_URL=http://ai-proxy:8080
   AI_UPSTREAM_HOST=api.openai.com          # or your regional OpenAI-compatible host
   AI_ALLOWED_UPSTREAM_HOSTS=api.openai.com
   AI_REGIONAL_MODEL=gpt-4o-mini
   ```
3. Start with `docker compose --profile ai up -d`.

---

## Local Verification & CI

```bash
./deploy/scripts/check.sh
```

Runs `ruff` linting, the full `pytest` suite (including `assert_conforms()` with canary PII across Starter, Clinical PHI, and B2B editions, AST downward-DAG layer checks, clean-room checks, and 500-line file budgets), `bandit` static security scanning, and `pip-audit` on both root and AI service requirements.

---

## Documentation Hub

Start with **[docs/README.md](docs/README.md)** or jump straight to a guide:

- **[Plain-English Overview](docs/overview.md)** — non-technical guide with everyday analogies for every component.
- **[Metamodel Architecture & Advantages](docs/metamodel-architecture.md)** — deep dive into M2/M1/M0 governance, lattice math, policy algebra, and why structural invariants beat prompt guardrails.
- **[Functionalities & Capabilities](docs/functionalities.md)** — complete catalog of security, data-rights, multi-tenancy, AI governance, and operational capabilities.
- **[Visual Architecture Blueprint](docs/architecture.md)** — Mermaid diagrams for the 4-layer DAG, container/network/secret isolation, encryption + RLS model, governed AI sequence, and policy decision flow.
- **[Technical Reference](docs/technical-reference.md)** — as-built module, 11-table database schema, HTTP API, error code, and environment variable reference.
- **[Building Your Own Edition](docs/building-an-edition.md)** — step-by-step guide to creating a new domain edition with custom lattices, regions, auth, and `ASSISTANT` / `GUARDIAN` pipelines.
- **[Security Policy](SECURITY.md)** & **[Contributing](CONTRIBUTING.md)**.

---

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
