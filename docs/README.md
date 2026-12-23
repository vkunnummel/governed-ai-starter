# Documentation Hub

Welcome to the **`governed-ai-starter`** documentation. The guides describe the current implementation. The [starter release design](starter-release-design.md) tracks proposed changes and their acceptance tests.

---

## Reading Paths by Role

| If you are… | Start here | Then read |
| --- | --- | --- |
| **Trying the demo** | [Two-editor walkthrough](demo.md) | [Automated checks](demo.md#automated-checks) |
| **Evaluating the architecture** | [Plain-English Overview](overview.md) | [Metamodel Architecture & Advantages](metamodel-architecture.md) → [Functionalities & Capabilities](functionalities.md) |
| **Reviewing security & compliance** | [Visual Architecture Blueprint](architecture.md) | [Metamodel Architecture & Advantages](metamodel-architecture.md) → [Security Policy](../SECURITY.md) → [Technical Reference](technical-reference.md) |
| **Building a new domain edition** | [Building Your Own Edition](building-an-edition.md) | [Technical Reference](technical-reference.md) → [`editions/starter/README.md`](../editions/starter/README.md) |
| **Operating or deploying the stack** | [Persistent setup](../README.md#persistent-development-setup) | [Choosing an AI destination](ai-destinations.md) → [Technical Reference](technical-reference.md) → [`services/ai/README.md`](../services/ai/README.md) → [`services/ai-proxy/README.md`](../services/ai-proxy/README.md) |

---

## Documentation Index

### Conceptual & Architectural Guides
- **[Plain-English Overview](overview.md)** — Non-technical introduction explaining the four core promises and the five building blocks using everyday analogies.
- **[Metamodel Architecture & Advantages](metamodel-architecture.md)** — Deep dive into the M2/M1/M0 metamodel design, information-flow sensitivity lattices, consent-before-the-floor policy algebra, effect-typed capabilities, Style B pipelines, cryptographic seams, and why structural governance outperforms prompt-level guardrails.
- **[Functionalities & Capabilities](functionalities.md)** — Complete catalog of multi-tenancy, encryption, data rights, server-proxied AI governance, edition extensibility, and DevSecOps features.
- **[Visual Architecture Blueprint](architecture.md)** — Five Mermaid diagrams covering the 4-layer DAG, container/network/secret isolation, encryption + RLS + Catalogue flow, end-to-end governed AI sequence, and backend policy decision flow.

### Engineering & Extension Guides
- **[Technical Reference (As-Built)](technical-reference.md)** — Module maps, core schema, HTTP API reference, error codes, and full environment variable reference for every service.
- **[Building Your Own Edition](building-an-edition.md)** — Practical walkthrough for building your own regulated or SaaS edition with custom lattices, regional retention floors, custom auth, and `ASSISTANT` / `GUARDIAN` AI pipelines.

### Component READMEs
- **[`packages/metamodel/README.md`](../packages/metamodel/README.md)** — Framework-free M2 metamodel kernel (`governed_metamodel`).
- **[`packages/core/README.md`](../packages/core/README.md)** — Backend-only multi-tenant FastAPI + PostgreSQL 18 platform (`governed_core`).
- **[`editions/starter/README.md`](../editions/starter/README.md)** — Minimal "Workspace Notes" reference edition & zero-build smoke client.
- **[`services/ai/README.md`](../services/ai/README.md)** — Stateless HMAC-verified server-proxied AI runtime & local dev `mock-llm`.
- **[`services/ai-proxy/README.md`](../services/ai-proxy/README.md)** — Config-only non-root nginx credential-injecting egress proxy.
