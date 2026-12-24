# Governed AI Starter

Build a multi-tenant FastAPI app where people decide what goes to an AI model and what gets saved. The included **Workspace Notes** app checks consent twice. Try withdrawing a teammate’s consent after previewing a shared note and watch the model request count stay at zero.

## Try it without a provider key

From the repository root, run this with Bash, Python 3.10+ and local Docker with Compose 2.24.4+ on Linux or macOS.

```bash
python3 deploy/scripts/demo.py
```

The demo builds the images, starts a temporary PostgreSQL 18 database and runs six checks against a local mock. It prints a loopback URL and temporary logins so you can [repeat the experiment in two browser windows](docs/demo.md). Use synthetic data only. Press Enter in the terminal to remove the demo and its data.

**What would you send?** Known-name redaction replaces Casey and Northstar in the preview below. The email address remains visible. You can edit the text and review it again before approving the request. Saving the resulting draft takes a separate action.

![Workspace Notes preview with the member and workspace names replaced, a visible synthetic email address and the Development mock destination](docs/images/preview.png)

## How a request travels

![FastAPI checks consent at preview and again at send. Withdrawal blocks the request. Approved requests go through the AI service to the local mock or through a regional proxy to an approved provider.](docs/images/governed-request.svg)

[Try withdrawing consent between preview and send](docs/demo.md#repeat-it-in-the-browser) or [explore the full architecture](docs/architecture.md).

- **Who can see a note?** The app checks permissions. PostgreSQL enforces row-level security for the runtime role. The AI service has no database credentials.
- **Who can approve a send?** The workspace switch and [required consents](editions/starter/README.md#whose-consent-is-required) must allow it. A single-use preview binds the request to the text, destination and note revision. The user reviews the draft before saving.
- **Where is the provider key?** The demo needs none. In the bundled [regional deployment](docs/ai-destinations.md#approve-a-regional-deployment), only the egress proxy mounts the provider key. Operators must separately verify provider location, retention and compliance.
- **What happens when someone leaves?** The workspace has [one calendar month to restore a removed member](editions/starter/README.md#member-recovery). After that, cleanup permanently deletes their private notes and preserves shared and restricted notes. Deleted-note trash has a separate seven-day window.

Read the [metamodel design](docs/metamodel-architecture.md), [build your own edition](docs/building-an-edition.md) or go straight to [persistent development setup](#persistent-development-setup).

## Repository Layout

```text
governed-ai-starter/
├── packages/
│   ├── metamodel/        # governed_metamodel: pure M2 kernel + secret_files loader (Pydantic only)
│   └── core/             # governed_core: multi-tenant FastAPI + PG18 FORCE RLS + crypto + AI seam
├── editions/
│   └── starter/          # Reference M1 edition ("Workspace Notes" + Suggest Action Items AI draft)
├── services/
│   ├── ai/               # HMAC-verified server-proxied AI runtime (+ local dev mock LLM)
│   └── ai-proxy/         # Config-only credential-injecting non-root nginx egress proxy
├── deploy/               # Caddyfile, env.example, DB role SQL, bootstrap & check scripts
├── docs/                 # Overview, Metamodel Architecture, Functionalities, Visual Blueprint, Guides
├── tests/                # Metamodel, AI runtime, core invariants, Starter/Clinical/B2B conformance, clean-room
├── Dockerfile
├── docker-compose.yml    # Profiles: default, migrate, dev-ai (zero API key!), ai (real provider), edge
└── alembic.ini           # Dual forward-only chains: core_0004 + starter_0006
```

Component READMEs:
- [`packages/metamodel/README.md`](packages/metamodel/README.md) — M2 metamodel kernel & conformance suite
- [`packages/core/README.md`](packages/core/README.md) — Multi-tenant FastAPI + PostgreSQL 18 core platform
- [`editions/starter/README.md`](editions/starter/README.md) — Reference "Workspace Notes" edition & smoke client
- [`services/ai/README.md`](services/ai/README.md) — HMAC-verified AI runtime & local `mock-llm`
- [`services/ai-proxy/README.md`](services/ai-proxy/README.md) — Config-only credential-injecting nginx egress proxy

---

## Persistent development setup

Run these commands from the repository root with Bash, Python 3 and Docker Compose v2 with `--wait` support. A fresh setup uses the local mock and synthetic data. No provider key is needed.

```bash
./deploy/scripts/bootstrap_dev.sh &&
  docker compose --profile dev-ai build &&
  docker compose --profile migrate run --rm migrate &&
  docker compose --profile dev-ai up -d
```

The bootstrap creates dev secrets once, waits for PostgreSQL, and provisions least-privilege roles. It preserves existing secrets and `.env`. If you already have a configuration, check that `AI_SERVICE_URL=http://ai:8003` and `AI_EGRESS_PROXY_URL=http://mock-llm:8080` are set for the local demo.

**Keep the database and matching keys together when planning backups.** If setup reports missing secrets, stop and follow the [recovery guide](docs/dev-recovery.md). Generating new keys cannot recover encrypted notes.

Open `http://127.0.0.1:8000`:
1. Create a workspace and add an encrypted note (try putting your own name in the note body).
2. Toggle **Workspace AI** and **My consent** ON.
3. Click **Suggest action items**. Known-name redaction replaces recognized names with `[MEMBER]` and `[WORKSPACE]`. Try adding `person@example.org` to see what can remain visible. After editing the prompt or changing the destination, click **Review changes**.
4. Check the final text and confirm the destination says **Development mock**. Click **Approve and send** to request a draft. Edit the proposal or copy the draft. Only **Approve and save** changes the note.
5. Open **Export data** and confirm your passphrase to download [activity only](editions/starter/README.md#reviewing-decisions-and-exporting-data). Match the send, generation and save events by `request_id` without opening a copy of the note.

**Upgrading an existing installation?** Stop older app instances before running the migration step above. Upgrade API clients with the app and reload open tabs. Members upgrading from before `core_0002` must renew AI consent. Direct execution without a [reviewed preview](editions/starter/README.md#reviewing-an-ai-request) now fails. Notes created before `starter_0004` remain readable and editable. AI is disabled on those notes because they lack [consent history](editions/starter/README.md#whose-consent-is-required). Clients must include the last-seen `revision` in the `PATCH` body and the `DELETE` query string for notes. See [saving notes and resolving conflicts](editions/starter/README.md#saving-notes-and-resolving-conflicts).

**Upgrading a custom edition?** Startup validation now fails closed if a custom edition overrides a built-in core region, declares non-monotonic `lattice_levels` (must satisfy `external < personal <= shared <= restricted`), assigns `external` as a tenant table's `default_sensitivity`, marks an edition table `export=True` without a collector in `edition.export.scopes`, or ends a `GUARDIAN` pipeline on an `AIStep` without a following `DeterministicStep` or required `DRAFT_APPROVAL` checkpoint. Fix any reported startup errors before deploying; the bundled Starter edition already conforms.

### Choosing a destination

[Try local inference with cloud disabled](docs/ai-destinations.md#try-local-inference-with-cloud-disabled) or [configure an approved regional provider](docs/ai-destinations.md#approve-a-regional-deployment). The preview lists destinations that meet policy, quality and recent readiness checks. A local-only request cannot fall back to cloud.

If AI is unavailable, you can still edit and save notes. See [AI availability and cleanup health](docs/operations.md) for the emergency switch, process-local budget and replay limits, and the cleanup probe.

**Provider upgrade.** Update the app, AI service and proxy together. Real regional routes require an operator-approved region, deployment, endpoint and model. Verify the provider's processing location and retention separately.

---

## Local Verification & CI

```bash
./deploy/scripts/check.sh
```

With development dependencies and a migrated test database, the script runs Ruff, pytest, Bandit and, when installed, pip-audit. The [conformance tests](tests/starter/test_starter_conformance.py) use synthetic canaries for Starter and the clinical follow-up and link guardian examples. The B2B example checks registration and permissions.

The [Docker CI job](.github/workflows/ci.yml) runs the [demo checks](docs/demo.md#automated-checks) on a fresh database and on an upgrade from baseline migrations (`core_0001` and `starter_0001`) seeded with synthetic legacy records. The browser test covers consent withdrawal and conflicting edits. These tests use a mock and provide no evidence about a live provider’s behavior.

---

## Documentation Hub

Start with **[docs/README.md](docs/README.md)** or jump straight to a guide:

- **[Plain-English Overview](docs/overview.md)** — non-technical guide with everyday analogies for every component.
- **[Metamodel Architecture & Advantages](docs/metamodel-architecture.md)** — deep dive into M2/M1/M0 governance, lattice math, policy algebra, and why structural invariants beat prompt guardrails.
- **[Functionalities & Capabilities](docs/functionalities.md)** — complete catalog of security, data-rights, multi-tenancy, AI governance, and operational capabilities.
- **[Visual Architecture Blueprint](docs/architecture.md)** — Mermaid diagrams for the 4-layer DAG, container/network/secret isolation, encryption + RLS model, governed AI sequence, and policy decision flow.
- **[Technical Reference](docs/technical-reference.md)** — as-built module, database schema, HTTP API, error code, and environment variable reference.
- **[Building Your Own Edition](docs/building-an-edition.md)** — step-by-step guide to creating a new domain edition with custom lattices, regions, auth, and `ASSISTANT` / `GUARDIAN` pipelines.
- **[Security Policy](SECURITY.md)** & **[Contributing](CONTRIBUTING.md)**.

---

## License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
