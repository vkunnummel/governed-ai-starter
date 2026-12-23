# Visual Architecture Blueprint

Visual companion to the [Plain-English Overview](overview.md) and [Technical Reference](technical-reference.md).

---

## 1. Four-Layer Platform & Strict Downward DAG

```mermaid
flowchart TD
    subgraph L0["M2 Kernel — Domain & Vendor Neutral"]
        M2["governed_metamodel<br/>SensitivityLattice · Catalogue · AICapability (ASSISTANT / GUARDIAN)<br/>Server Policy Solver · SignedEnvelope · Style B Pipeline · Conformance"]
    end

    subgraph L1["Platform Core — Backend Only"]
        CORE["governed_core<br/>Tenants & Roles · Decoupled Sessions (Seam A) · AES-256-GCM + AAD<br/>FORCE ROW LEVEL SECURITY · Pluggable Regions · Trash & GDPR Export<br/>Metadata-Driven core/ai/ Governance Seam (Seam B)"]
    end

    subgraph L2["M1 Edition — Replace With Your Domain"]
        ED["editions/starter (Workspace Notes)<br/>Roles (owner / editor / managed) · notes Table (FORCE RLS)<br/>CRUD + Search + Trash + Export · Style B AI Pipeline · Smoke Client"]
    end

    subgraph L3["Stateless Server-Proxied AI Services — Zero DB Access"]
        AI["services/ai (:8003)<br/>POST /v1/execute<br/>HMAC · ReplayCache · MonthlyBudget · Sanitizer"]
        PROXY["services/ai-proxy (:8080)<br/>Config-Only Nginx<br/>Bearer Key Injection + Pinned TLS"]
    end

    CORE -->|"depends on"| M2
    ED -->|"depends on"| CORE
    ED -->|"depends on"| M2
    AI -->|"depends on"| M2

    ED -. "HTTP + HMAC SignedEnvelope" .-> AI
    AI -. "HTTP (zero credentials)" .-> PROXY
```

---

## 2. Container, Network Isolation & Secret Ownership Map

```mermaid
flowchart LR
    USER["Browser / Client"]

    subgraph EDGE_NET["edge (172.30.20.0/24)"]
        CADDY["caddy (--profile edge)<br/>TLS · 128 KiB Body Cap<br/>Secrets: none"]
        APP["app (127.0.0.1:8000)<br/>Non-root uid 10010 · read_only<br/>Secrets: app.env, key.env"]
    end

    subgraph DB_NET["db_internal (internal: true)"]
        PG["postgres:18 :5432<br/>FORCE RLS on all tenant tables<br/>Secret: postgres_password"]
        MIG["migrate (--profile migrate, one-shot)<br/>alembic upgrade heads<br/>Secret: owner.env ONLY"]
    end

    subgraph AI_NET["ai_internal (internal: true)"]
        AI["ai (:8003, --profile ai / dev-ai)<br/>uid 10014 · zero provider keys<br/>Secret: ai.env (HMAC only)"]
    end

    subgraph EGRESS_INT["ai_egress_internal (internal: true)"]
        PROXY["ai-proxy (:8080, --profile ai)<br/>non-root nginx · read_only<br/>Secret: ai_provider_key ONLY"]
        MOCK["mock-llm (:8080, --profile dev-ai)<br/>Local zero-key dev upstream"]
    end

    subgraph EGRESS_WAN["ai_egress_wan (HTTPS)"]
        LLM["Configured OpenAI-Compatible Provider<br/>Pinned Host + TLSv1.2+ + /v1/chat/completions"]
    end

    USER --> CADDY
    CADDY --> APP
    APP --> PG
    MIG -. "migrations only" .-> PG
    APP --> AI
    AI --> PROXY
    AI -. "dev-ai profile" .-> MOCK
    PROXY --> LLM
```

---

## 3. End-to-End Governed AI Flow (Stateless Two-Step Checkpoints)

```mermaid
sequenceDiagram
    autonumber
    actor User as Authenticated Non-Managed Member
    participant App as Edition + governed_core
    participant DB as PostgreSQL 18 (FORCE RLS)
    participant AI as services/ai (:8003)
    participant Proxy as services/ai-proxy (:8080)
    participant LLM as Upstream Provider

    App->>AI: Background readiness poll without note or user data
    AI-->>App: Available adapter IDs and configuration fingerprints
    Note over User,DB: Step 1 — Preview (zero outbound AI calls)
    User->>App: POST /api/v1/notes/{id}/assistant/actions/preview
    App->>DB: Check assistant_enabled, RLS visibility, note history, active members, ai_consents
    DB-->>App: Decrypted note + authoritative DataContext
    App->>App: DeterministicStep: scrub_member_names -> [MEMBER] / [WORKSPACE]
    App->>App: Check policy, cached fingerprints, quality and readiness
    App->>DB: Store keyed digest and five-minute expiry
    App-->>User: preview_text + revision + destinations + selected ID + preview_ref + expires_at
    Note over User,App: Repeat preview after changing the text or destination

    Note over User,LLM: Step 2 — Approve and send
    User->>App: POST .../assistant/actions/execute (preview_ref, approve_send, prompt_text, revision, preferred_backend_id)
    App->>App: Verify member quota + DataContext + consents BEFORE burning workspace quota
    App->>App: Recheck known names and final prompt size
    App->>App: M2 Policy Solver + monotonic narrower + sign_envelope (HMAC-SHA256, 60s TTL)
    App->>DB: Consume the reference and record send approval in one commit
    App->>AI: POST /v1/execute (one signed backend and destination fingerprint)
    AI->>AI: Verify HMAC + TTL/skew + ReplayCache + assert_backend_allowed + MonthlyBudget
    AI->>AI: Match fingerprint and verify regional proxy approval
    AI->>Proxy: POST /v1/chat/completions (zero Authorization header, untrusted_input tags)
    Proxy->>Proxy: Strip incoming headers, reject query string, inject Bearer key from file
    Proxy->>LLM: HTTPS POST /v1/chat/completions (TLSv1.2+, strict CA verify)
    LLM-->>Proxy: Structured JSON completion
    Proxy-->>AI: Bounded response (<= 256 KiB)
    AI->>AI: Fixpoint HTML & URL/scheme sanitizer (depth <= 16)
    AI-->>App: {"execution": "server", "backend_id": "...", "output": {...}}
    App->>App: assert_backend_allowed + StrictModel validation (ActionItemsDraft, extra=forbid)
    App->>DB: Record generation with signed request ID and backend
    App-->>User: Draft and request_id (note unchanged)

    Note over User,DB: Step 3 — Explicit Human Save
    User->>App: PATCH /api/v1/notes/{id} (approved edits, revision and draft_request_id)
    App->>DB: Lock and check access, update where revision matches under FORCE RLS
    alt Current revision
        App->>DB: Verify the draft link and commit note and save event together
        App-->>User: Updated note and incremented revision
    else Concurrent edit
        App-->>User: HTTP 409, keep draft and review latest note
    end
```

---

## 4. Consent-Before-the-Floor & Server Backend Tier Decision Flow

```mermaid
flowchart TD
    REQ["AI Request (actor, entities, capability)"] --> ROLE{"Actor role category?"}
    ROLE -->|"MANAGED"| DENY_M["DENY: managed_role_forbidden"]
    ROLE -->|"OWNER / MANAGER / PARTICIPANT"| SW{"Workspace switch ON<br/>& permission held?"}
    SW -->|"No"| DENY_SW["DENY: assistant_off / not_allowed"]
    SW -->|"Yes"| CTX["Resolve DataContext under RLS<br/>(TableSpec metadata ∪ Edition.resolve_entity)"]

    CTX --> HIST{"Workspace Notes history known<br/>and recorded members active?"}
    HIST -->|"No"| DENY_H["DENY: consent_review_required"]
    HIST -->|"Yes"| SENS{"Effective Sensitivity<br/>(Join-Semilattice)"}
    SENS -->|"Restricted / PHI or MANAGED subject"| L_RES["RESTRICTED / TOP<br/>(Floor-Locked to Local / Regional)"]
    SENS -->|"Shared note or shared history"| L_SHA["SHARED"]
    SENS -->|"Caller's personal data only"| L_PER["PERSONAL"]

    L_RES --> CONS_R{"ALL consentable subjects<br/>+ actor granted?"}
    CONS_R -->|"No"| DENY_C["DENY: consent_missing"]
    CONS_R -->|"Yes"| ALLOW_REG["Allowed: LOCAL_SERVER + REGIONAL_CLOUD<br/>(NON_REGIONAL_CLOUD blocked by floor)"]

    L_SHA --> CONS_S{"ALL subjects + actor<br/>granted?"}
    CONS_S -->|"No"| DENY_SC["DENY: subject_consent_missing"]
    CONS_S -->|"Yes"| NR_S{"Unanimous allow_non_regional<br/>across ALL subjects?"}
    NR_S -->|"No"| ALLOW_REG
    NR_S -->|"Yes"| ALLOW_ALL["Allowed: LOCAL_SERVER + REGIONAL_CLOUD + NON_REGIONAL_CLOUD"]

    L_PER --> CONS_P{"Actor ai_consents.granted?"}
    CONS_P -->|"No"| DENY_C
    CONS_P -->|"Yes"| NR_P{"Actor allow_non_regional?"}
    NR_P -->|"No"| ALLOW_REG
    NR_P -->|"Yes"| ALLOW_ALL

    ALLOW_REG --> NAR["Monotonic PolicyNarrower<br/>(allowed & narrowed — signed into envelope)"]
    ALLOW_ALL --> NAR
    NAR --> SEL{"select_backend<br/>(privacy -> cost -> quality -> id)"}
    SEL -->|"Match"| SIGN["Sign HMAC Envelope & Execute"]
    SEL -->|"Empty (no fallback)"| UNAVAIL["403 ai_not_allowed / 503 assistant_unavailable"]
```

---

## 5. Single Declarative `Catalogue`, AES-256-GCM + AAD & `FORCE RLS`

Every persistent table is declared **once** as an M2 `TableSpec` (`plain` / `encrypted` / `secret`). That single declaration simultaneously drives five security and data-rights subsystems:

```mermaid
flowchart LR
    CAT["Declarative Catalogue<br/>(TableSpec: plain / encrypted / secret)"]

    CAT -->|"scope='tenant' -> ENABLE + FORCE RLS"| RLS["PostgreSQL 18 FORCE RLS<br/>app_can_see(group_id)<br/>app_runtime (NOBYPASSRLS)"]
    CAT -->|"encrypted={'col': 'text|json|bytes'}"| ENC["AES-256-GCM + AAD<br/>DATA_KEYS rotation<br/>AAD = table.col|group_id|row_id"]
    CAT -->|"secret=('passphrase_hash', ...)"| AI_BLK["AI Secret-Column Blocker<br/>validate_spec() rejects secret FieldRefs"]
    CAT -->|"purpose + encrypted + retention"| PRIV["Live GET /api/v1/privacy<br/>+ 7-day Encrypted Trash"]
    CAT -->|"export=True + export_scope"| EXP["2-Step GDPR ZIP Export<br/>(README.txt + data.json + manifest.json)"]

    LOOKUP["LOOKUP_KEY (distinct 32B key)"] -->|"HMAC-SHA256"| LIM["lockouts & rate_windows"]
    LOOKUP -->|"domain-separated pepper"| SCRYPT["scrypt2 Passphrase Hashes"]
```

