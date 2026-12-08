# Plain-English Overview

This guide explains how **`governed-ai-starter`** works without jargon, using everyday analogies for each building block.

For deeper reading, see the [Documentation Hub](README.md), [Metamodel Architecture & Advantages](metamodel-architecture.md), [Functionalities & Capabilities](functionalities.md), and [Visual Architecture Blueprint](architecture.md).

---

## 1. Why Build AI This Way?

Many AI-enabled apps send user records directly to cloud models behind the scenes, mix tenant data in shared databases, hold external API keys inside the main web process, or let AI agents write directly back to the database.

**`governed-ai-starter`** is built around four simple, enforceable promises:

1. **Off by default — two locks required.** AI only runs when both the **workspace-wide switch** *and* **your personal consent** are turned on. On shared records, **every** person involved must consent — and turning consent off revokes access immediately.
2. **Restricted data stays inside its boundary.** Sensitive records (such as data involving managed/supervised accounts or marked `restricted` / `phi`) are floor-locked to local or in-region server backends and can never leave that sovereignty boundary — even if someone clicks "allow non-regional AI."
3. **Preview before send — approve before save.** Known member and workspace names are automatically replaced with `[MEMBER]` and `[WORKSPACE]` before you even see the preview. If you edit the preview prompt, a second deterministic pass re-scrubs it before sending, and AI output is always returned as an **editable draft** — never saved to the database automatically.
4. **Open export — zero lock-in.** Every tenant's data is encrypted at rest and isolated in its own PostgreSQL compartment, yet any authorized member who re-confirms their passphrase can inspect the live `/api/v1/privacy` catalog, restore items deleted within 7 days, export a complete decrypted ZIP archive, or permanently delete their workspace at any time.

---

## 2. The Five Building Blocks

| Component | Everyday Analogy | What It Does |
| --- | --- | --- |
| **[`packages/metamodel`](../packages/metamodel/README.md)** | **The Rulebook** | A tiny, framework-free library encoding the non-negotiable privacy math: sensitivity lattices, role boundaries, consent rules, HMAC-signed envelopes, Style B pipelines, and automated conformance tests. |
| **[`packages/core`](../packages/core/README.md)** | **The Bank Vault** | Handles workspaces, members, sessions, permissions, row-level database isolation (`FORCE RLS`), AES-256-GCM encryption, 7-day undo trash, live `/privacy` disclosure, GDPR ZIP export, and the AI governance checkpoint. |
| **[`editions/starter`](../editions/starter/README.md)** | **Your Application** | The domain-specific layer you replace with your own product. Ships with a minimal **Workspace Notes** example showing encrypted notes and a *"Suggest action items"* AI draft workflow. |
| **[`services/ai`](../services/ai/README.md)** | **The Careful Helper** | Verifies the signed envelope, enforces replay protection and monthly budgets across up to three server-proxied tiers (local vLLM, regional cloud proxy, opt-in non-regional cloud proxy), and strips stray HTML or links from model replies — with **zero database access, zero API keys, and zero internet access**. |
| **[`services/ai-proxy`](../services/ai-proxy/README.md)** | **The Mailroom Clerk** | A minimal non-root nginx proxy that is the *only* component holding the external LLM API key. It strips incoming headers, verifies HTTPS certificates, and posts strictly to one pre-approved `/v1/chat/completions` endpoint. |

---

## 3. What Happens During a Real AI Request?

Imagine an editor writes a note titled *"Launch prep with Dana"* inside workspace *"Northstar"* and clicks **Suggest action items**:

1. **Preview (zero network calls to AI):** The app checks that the workspace AI switch is ON, the editor is not a managed account, and every person represented in the note has granted AI consent. It replaces `Dana` → `[MEMBER]` and `Northstar` → `[WORKSPACE]`, solves which server backend tiers are legal, and shows the exact scrubbed prompt on screen.
2. **Execute (human-approved, cryptographically sealed):** The editor reviews or edits the prompt and clicks **Generate draft**. A second deterministic pass re-scrubs any names the editor may have typed back in. The core signs a short-lived HMAC-SHA256 envelope locking in the exact allowed backend list and sends it over an internal Docker network to `services/ai`.
3. **Stateless inference & sanitization:** `services/ai` verifies the HMAC signature, checks its replay cache and monthly budget cap, picks the most private allowed server backend, and forwards the prompt to `services/ai-proxy` (or `mock-llm` locally). `services/ai-proxy` injects the provider Bearer token and calls the pinned HTTPS endpoint. `services/ai` strips any stray HTML or links from the JSON reply and returns it to the app.
4. **Explicit human save:** The app validates the reply against the strict `ActionItemsDraft` schema and displays the suggested items as a read-only draft. Nothing is written to PostgreSQL unless the editor explicitly clicks **Append approved draft to note**.

---

## 4. Who Is This Starter Built For?

- **Teams building privacy-sensitive or regulated AI products** (enterprise workspaces, healthcare/clinical notes, education, legal, HR) who need enforceable tenant isolation, regional data residency, and provable non-autonomous AI from day one.
- **Security & platform engineers** who want a clean, auditable reference implementation of PostgreSQL 18 `FORCE RLS` + application-layer AES-256-GCM + AAD + credential-isolated LLM egress proxying — without wading through 50,000 lines of framework magic.
- **Architects instantiating multiple domain editions** on one shared, conformance-tested governance kernel.
