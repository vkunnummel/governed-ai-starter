# Plain-English Overview

This guide explains how **`governed-ai-starter`** works without jargon, using everyday analogies for each building block.

For deeper reading, see the [Documentation Hub](README.md), [Metamodel Architecture & Advantages](metamodel-architecture.md), [Functionalities & Capabilities](functionalities.md), and [Visual Architecture Blueprint](architecture.md).

---

## 1. Why Build AI This Way?

Many AI-enabled apps send user records directly to cloud models behind the scenes, mix tenant data in shared databases, hold external API keys inside the main web process, or let AI agents write directly back to the database.

**`governed-ai-starter`** is built around four simple, enforceable promises:

1. **AI starts off.** The workspace switch must be on. The requester and each [recorded participant who can give consent](../editions/starter/README.md#whose-consent-is-required) need current grants. Workspace Notes derives participants from membership and visibility when a note is saved. It cannot identify everyone mentioned in free text. Withdrawal blocks new approvals.
2. **Restricted data has fewer destinations.** The policy limits restricted requests to configured local or approved regional routes. Managed readers of shared notes raise that restriction and cannot grant consent themselves. Operators must [verify actual processing location and retention](ai-destinations.md#approve-a-regional-deployment).
3. **Review before sending and saving.** Known-name redaction replaces recognized member and workspace names with `[MEMBER]` and `[WORKSPACE]`. Other details such as `person@example.org` can remain. Review the final prompt and destination before sending. You decide separately whether to save the result.
4. **Data access and recovery.** The public `/api/v1/privacy` catalog describes retention. After confirming their passphrase, owners can [review workspace activity](../editions/starter/README.md#reviewing-decisions-and-exporting-data) and editors can review their own. Full exports also include visible notes. Only the author can restore a private note from seven-day trash. A workspace owner can [restore a removed member for one calendar month](../editions/starter/README.md#member-recovery) or permanently delete the workspace after confirming their passphrase.

---

## 2. The Five Building Blocks

| Component | Everyday Analogy | What It Does |
| --- | --- | --- |
| **[`packages/metamodel`](../packages/metamodel/README.md)** | **The Rulebook** | A tiny, framework-free library encoding the non-negotiable privacy math: sensitivity lattices, role boundaries, consent rules, HMAC-signed envelopes, Style B pipelines, and automated conformance tests. |
| **[`packages/core`](../packages/core/README.md)** | **The Bank Vault** | Handles workspaces, members, sessions, permissions, row-level database isolation (`FORCE RLS`), AES-256-GCM encryption, 7-day undo trash, live `/privacy` disclosure, GDPR ZIP export, and the AI governance checkpoint. |
| **[`editions/starter`](../editions/starter/README.md)** | **Your Application** | The domain-specific layer you replace with your own product. Ships with a minimal **Workspace Notes** example showing encrypted notes and a *"Suggest action items"* AI draft workflow. |
| **[`services/ai`](../services/ai/README.md)** | **The Careful Helper** | Verifies the signed envelope, checks [process-local replay history and monthly counters](operations.md#budget-and-replay-limits) across up to three server-proxied tiers (local vLLM, regional cloud proxy, opt-in non-regional cloud proxy), and strips stray HTML or links from model replies — with **zero database access, zero API keys, and zero internet access**. |
| **[`services/ai-proxy`](../services/ai-proxy/README.md)** | **The Mailroom Clerk** | A minimal non-root nginx proxy that is the *only* component holding the external LLM API key. It strips incoming headers, verifies HTTPS certificates, and posts strictly to one pre-approved `/v1/chat/completions` endpoint. |

---

## 3. What Happens During a Real AI Request?

Imagine an editor writes a note titled *"Launch prep with Dana"* inside workspace *"Northstar"* and clicks **Suggest action items**:

1. **Preview (zero network calls to AI):** The app checks that the workspace AI switch is ON, the editor is not a managed account, and the requester and recorded participants who can consent have current grants. Missing participants or unknown history block AI for that note. It replaces `Dana` → `[MEMBER]` and `Northstar` → `[WORKSPACE]`, checks permitted destinations against recent readiness and quality data, and shows the prompt and destination selector.
2. **Approve and send.** After editing text or selecting a different destination, the editor clicks **Review changes** to see a fresh preview. **Approve and send** authorizes one request within five minutes. The app rechecks permission, consent, note revision, text and destination, consumes the reference, then sends a signed envelope to `services/ai`.
3. **Stateless inference & sanitization:** `services/ai` verifies the HMAC signature, checks its in-memory replay cache and monthly request counter, checks the destination fingerprint, and forwards the prompt to `services/ai-proxy` (or `mock-llm` locally). `services/ai-proxy` injects the provider Bearer token and calls the pinned HTTPS endpoint. `services/ai` strips any stray HTML or links from the JSON reply and returns it to the app.
4. **Explicit human save:** The app validates the reply against the strict `ActionItemsDraft` schema and displays the suggested items as a read-only draft. The source note stays unchanged until the editor clicks **Approve and save**.

---

## 4. Who Is This Starter Built For?

- **Teams building privacy-sensitive or regulated AI products** (enterprise workspaces, healthcare/clinical notes, education, legal, HR) who need enforceable tenant isolation, regional data residency, and provable non-autonomous AI from day one.
- **Security & platform engineers** who want a clean, auditable reference implementation of PostgreSQL 18 `FORCE RLS` + application-layer AES-256-GCM + AAD + credential-isolated LLM egress proxying — without wading through 50,000 lines of framework magic.
- **Architects instantiating multiple domain editions** on one shared, conformance-tested governance kernel.
