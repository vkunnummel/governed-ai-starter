# Metamodel Architecture & Its Advantages for Governed AI

This document explains **why** `governed-ai-starter` centers its entire platform around a tiny, framework-free **M2 metamodel (`governed_metamodel`)**, how the three-level architecture (`M2 → M1 → M0`) works in practice, and what concrete security, compliance, and engineering advantages it unlocks over conventional AI frameworks.

---

## 1. The Core Problem: Probabilistic Guardrails Fail Under Adversarial & Regulatory Pressure

Most AI applications bolt governance onto the outside of an LLM workflow using one of three fragile patterns:

1. **Prompt-level rules** (*"Never leak user names; never send restricted records to external APIs"*) — easily bypassed by prompt injection, model drift, or a developer forgetting a prompt template.
2. **Scattered `if` checks in HTTP handlers** — every new route, model provider, or data table creates a new chance to forget a consent check, miss a co-subject, or downgrade sensitivity when two records are joined.
3. **Privileged agent tool loops** — giving an LLM autonomous write tools turns prompt injection directly into unauthorized database mutations.

In regulated, multi-tenant, or privacy-sensitive domains (enterprise workspaces, healthcare, education, legal, finance), **"usually respects privacy"** is indistinguishable from **"violates privacy."**

**The metamodel thesis:** move governance out of prompts and ad-hoc handlers into **formal, composable, machine-verified structures** where illegal states are either **unrepresentable in types** or **rejected fail-closed at startup, before signing, and in CI**.

---

## 2. The Three-Level Metamodel Hierarchy (`M2 → M1 → M0`)

`governed-ai-starter` borrows classic Meta-Object Facility (MOF) stratification and adapts it specifically for governed AI systems:

```mermaid
flowchart TD
    subgraph M2["M2 — Metamodel Kernel (packages/metamodel)"]
        M2_DESC["Domain- & vendor-neutral rules of what ANY valid governed AI app must satisfy:<br/>SensitivityLattice · TableSpec/Catalogue · RoleCategory · JurisdictionFloor<br/>AICapability (ASSISTANT / GUARDIAN) · Policy Solver · SignedEnvelope · Style B Pipeline · assert_conforms()"]
    end

    subgraph M1["M1 — Platform Core + Domain Edition (packages/core + editions/*)"]
        M1_CORE["governed_core<br/>Executes M2 contracts over FastAPI + PostgreSQL 18 FORCE RLS + AES-256-GCM"]
        M1_ED["Concrete Edition (e.g. Starter Notes, Clinical PHI, B2B Projects)<br/>Declares concrete Roles, Tables, Lattice, Regions, Capabilities & Pipelines"]
    end

    subgraph M0["M0 — Live Runtime Instances (Tenants, Requests, Envelopes)"]
        M0_DESC["Live encrypted tenant rows · Authoritative DataContext · Revocable ai_consents<br/>HMAC-SHA256 SignedEnvelope -> services/ai -> services/ai-proxy -> StrictModel Draft"]
    end

    M2 -->|"constrains & validates at startup + CI"| M1_CORE
    M2 -->|"instantiated by"| M1_ED
    M1_ED -->|"registered into"| M1_CORE
    M1_CORE -->|"enforces fail-closed on every request"| M0
```

- **M2 (`packages/metamodel`)** has **zero** web, database, HTTP, or vendor dependencies (Pydantic v2 only). It defines the invariant mathematics once.
- **M1 (`packages/core` + `editions/<name>`)** instantiates M2 for a specific domain. The edition itself is an **executable M1 DSL** composed of smaller DSLs (roles, data catalogue, regions, and AI pipelines) — it declares the domain, core enforces the invariants, and `validate_spec(AppSpec)` rejects invalid editions fail-closed at boot.
- **M0 (runtime)** evaluates every live request against M1/M2 rules, signs a short-lived canonical `SignedEnvelope`, executes server-proxied inference in `services/ai`, and validates the sanitized reply against a strict output contract.

---

## 3. Six Structural Pillars of `governed_metamodel`

### Pillar 1 — Information-Flow Sensitivity Join-Semilattice (`SensitivityLattice`)
Data sensitivity is modeled as a finite **join-semilattice** `(levels, edges)` verified at construction time to be acyclic and to possess a unique **least upper bound (`join`)** for every pair of levels.

- Default chain: `external < public < personal < shared < restricted`.
- Custom lattices (chain or diamond) are first-class: a clinical edition can declare `external < public < clinician_note < care_team < phi`; an enterprise edition can add parallel sensitivity branches joining at `top()`.
- **Why a join-semilattice matters:** Whenever an AI request combines multiple rows, actors, or subjects, effective sensitivity is computed as `lattice.join_all(levels)`. It is **mathematically impossible** for a combination of inputs to have lower sensitivity than any individual input, and `can_flow(source, sink)` enforces that data never flows to a backend whose `max_sensitivity` does not dominate `source`.

### Pillar 2 — Consent-Before-the-Floor Policy Algebra (`compute_allowed_backends`)
Routing decisions are computed by a pure, deterministic solver (`policy.py`) enforcing six non-negotiable rules in strict order:

1. **`MANAGED` role isolation:** Any role mapped to `RoleCategory.MANAGED` (e.g., supervised account, patient, student) receives an empty backend set — even if a forged consent record is injected.
2. **Permission & scope check:** The actor's role must hold `capability.permission`, and `external_only=True` capabilities reject any context carrying tenant `subject_ids` or non-bottom sensitivity.
3. **Default-off explicit consent:** Missing or revoked consent denies all backends. Duplicate consent records for the same subject merge **fail-closed** (`granted = first.granted and second.granted`), so a denial always beats a stale grant.
4. **Unanimous co-subject consent:** On multi-subject records, **every** consentable subject represented in `DataContext` (plus the invoking actor) must hold active consent — including on floor-locked sensitivity levels.
5. **Upward-closed `JurisdictionFloor`:** Any sensitivity level in `floor.floor_locked_levels` (e.g., `restricted` or `phi`) can **never** leave `LOCAL_SERVER` or `REGIONAL_CLOUD` backends within `floor.allowed_regions`, regardless of whether every user clicked "allow non-regional AI."
6. **Non-regional unanimity & monotonic narrowing:** `NON_REGIONAL_CLOUD` requires unanimous `allow_non_regional=True` across *every* subject in `DataContext` (even non-consentable subjects, which automatically blocks `NON_REGIONAL_CLOUD` whenever a `MANAGED` subject is involved). Any edition or request `PolicyNarrower` is intersected (`core_allowed & narrowed`), so custom policy hooks can only **restrict** backends, never widen them.
7. **Zero-fallback backend selection (`select_backend`):** Selects deterministically by `(-privacy_rank, cost_rank, -quality_tier.rank, id)` strictly inside `allowed_backends`. If no allowed backend is available or meets `required_quality`, it returns `None` (`503`) rather than silently falling back to a less private tier.

### Pillar 3 — Effect-Typed Capabilities (`Authority` & `CapabilityRole`)
Capabilities carry explicit effect bounds in their type definition (`capabilities.py`):

| `CapabilityRole` | Permitted `Authority` | Internal Data Access | Structural Constraint |
| --- | --- | --- | --- |
| **`ASSISTANT`** | `Authority.DRAFT` only | Declared non-secret `FieldRef`s | Must be followed by a `DRAFT_APPROVAL` human checkpoint; never mutates the DB directly. |
| **`GUARDIAN`** | `Authority.ADVISORY` or `Authority.DETERMINISTIC` | **Zero** (`external_only=True`, `inputs=()`) | Must include at least one `DeterministicStep` and end with a `DeterministicStep` or required `DRAFT_APPROVAL` human checkpoint after the last `GUARDIAN` `AIStep`. |

There is **no `Authority.WRITE` or `Authority.EXECUTE` enum value** anywhere in the metamodel. Autonomous database mutations by AI are structurally unrepresentable.

### Pillar 4 — Style B Executable Pipelines (`pipeline.py`)
Instead of imperative prompt scripts, AI workflows are declarative tuples of typed steps executed by `PipelineRunner`:

```text
DeterministicStep (pre-scrub PII / enforce domain rules / optional Veto)
        │
        ▼
HumanCheckpoint (PREVIEW_BEFORE_SEND — pauses before any outbound call)
        │  (overrides restricted strictly to {checkpoint.prompt_key})
        ▼
DeterministicStep (mandatory post-preview re-scrub — validated at startup!)
        │
        ▼
AIStep (computes policy + narrower -> signs HMAC SignedEnvelope -> calls server AI -> StrictModel)
        │
        ▼
HumanCheckpoint (DRAFT_APPROVAL — mandatory after last ASSISTANT AIStep)
```

Every run produces a **zero-PII `ExecutionTrace`** recording step IDs, timings, status codes, and the actual backend ID used — never raw prompts or model outputs.

### Pillar 5 — Cryptographic Enforcement Seam (`SignedEnvelope` + Network Walls)
Policy decisions made in `governed_core` are not trusted on honor across process boundaries:

- `PipelineRunner` computes the monotonically narrowed `allowed_backends` set and binds it — alongside `capability_id`, `authority`, `effective_sensitivity`, `request_id`, `issued_at`, `expires_at` (max 300s TTL), and recursively frozen `payload` — under a canonical JSON **HMAC-SHA256 signature** (`AI_SHARED_SECRET`, with dual-secret rotation via `AI_SHARED_SECRET_PREVIOUS`).
- `services/ai` verifies the signature, clock skew, expiry, and `ReplayCache`, runs `assert_backend_allowed(envelope, chosen.id)` before calling any upstream model, enforces a monthly request cap, wraps prompts in `<untrusted_input>`, and runs a fixpoint HTML/URL sanitizer before returning JSON.
- `governed_core` independently re-verifies `assert_backend_allowed(envelope, response.backend_id)` and validates the output against the capability's `StrictModel` (`extra="forbid"`).
- Meanwhile, **neither `app` nor `services/ai` holds a single provider API key** — only `services/ai-proxy` (non-root nginx) reads `ai_provider_key` and has outbound internet access (`ai_egress_wan`).

### Pillar 6 — Automated CI Conformance Proof (`assert_conforms()`)
Traditional architecture docs drift from code within weeks. `governed_metamodel.conformance.assert_conforms()` turns architectural claims into an executable, reusable test suite that any edition runs in CI:

1. Static startup invariants (`validate_spec`).
2. `MANAGED` role isolation under forged consent.
3. Default-off consent denial.
4. Floor-locked sensitivity isolation against non-regional backends.
5. Unanimous co-subject consent (both regional and non-regional).
6. Adversarial `PolicyNarrower` monotonicity test (attempting to return all backends cannot widen `core_allowed`).
7. `GUARDIAN` rejection of internal subject contexts.
8. `SignedEnvelope` tamper, wrong-secret, expiry, and unlisted-backend rejection.
9. Hostile AI output rejection (`StrictModel`) with zero raw-output leakage into `ExecutionTrace`.
10. **Canary PII scrubbing proof:** injects known canary tokens into each registered pipeline and asserts the canary appears in **neither** the outbound `SignedEnvelope` **nor** the `ExecutionTrace`.

---

## 4. Concrete Advantages for Building Governed AI Products

1. **Zero-drift compliance posture:** Privacy disclosure (`/api/v1/privacy`), GDPR export scopes, RLS table checks, secret-column AI blocking, and sensitivity ceilings all read from the exact same declarative `Catalogue` and `AppSpec`.
2. **Defensible audit trail without logging PII:** Operators and auditors can inspect `AppSpec`, `ExecutionTrace`, and CI `assert_conforms()` reports without storing prompt logs or decrypted user text in observability sinks.
3. **True multi-edition portability:** Because `governed_core` and `services/ai` are domain-blind and lattice-agnostic, the same verified kernel instantiates radically different domains without editing core code — proven directly in [`tests/starter/test_starter_conformance.py`](../tests/starter/test_starter_conformance.py):
   - **Starter Workspace Notes Edition** (`default_lattice()`, `owner`/`editor`/`managed`, `ASSISTANT` draft pipeline).
   - **Clinical PHI Edition** (custom 5-level `CLINICAL_LATTICE` topped by `phi`, 6-year `2190`-day HIPAA region, custom `medical_director` owner role, custom `ai_clinical_notes` consent scope, plus external-only `GUARDIAN` link screening).
   - **B2B Enterprise Edition** (custom `org_owner`, delegated `remove_members`/`undo_deletions` for `org_admin`, roster-isolated `external_contractor` `PARTICIPANT`, `passphrase_auth_enabled=False`, and an edition-declared `scope="system"` OIDC state table).
4. **Clean separation of trust zones:** Compromising a model response cannot write to PostgreSQL; compromising `services/ai` yields zero database access and zero provider API keys; compromising `services/ai-proxy` yields zero tenant database access and zero encryption keys.
5. **Fast onboarding & low cognitive load:** The entire M2 kernel is ~1,500 lines of pure Python with every source file strictly under 500 lines. Engineers can read and verify the whole trust boundary in an afternoon.
