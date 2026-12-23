# Stateless Server-Proxied AI Runtime (`services/ai/`)

Edition-blind, database-free FastAPI inference boundary that sits on `internal: true` Docker networks (`ai_internal`, `ai_egress_internal`) with **zero internet access** and **zero provider API keys**.

---

## Security & Runtime Invariants

See [Choosing an AI destination](../../docs/ai-destinations.md) for shared settings. Each configured route must answer `GET /health`. The service publishes matching destination fingerprints on `/health/ready` and verifies the fingerprint on the signed request before dispatch.

- **Zero provider keys:** Startup refuses to boot if any provider key environment variable (`OPENAI_API_KEY`, `MISTRAL_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `AI_PROVIDER_API_KEY`, etc.) is set. Credentials live exclusively inside [`services/ai-proxy`](../ai-proxy/README.md).
- **Cryptographic envelope verification:** `POST /v1/execute` enforces `Content-Type: application/json`, strict body-size capping (`AI_MAX_BODY_BYTES`), HMAC-SHA256 verification (`AI_SHARED_SECRET` + rotation `AI_SHARED_SECRET_PREVIOUS`), TTL + clock-skew validation, and a bounded in-memory `ReplayCache` (10,000 entries).
- **Three server-proxied backend tiers (strictly inside `envelope.allowed_backends`):**
  - `local_vllm` (`AI_LOCAL_SERVER_URL`, `LOCAL_SERVER`, `AI_LOCAL_QUALITY` defaults to `standard`, privacy rank 4)
  - `regional_<region>` (`AI_EGRESS_PROXY_URL`, `REGIONAL_CLOUD`, `QualityTier.BASELINE`, privacy rank 3)
  - `non_regional_cloud` (`AI_NON_REGIONAL_PROXY_URL`, `NON_REGIONAL_CLOUD`, `QualityTier.BASELINE`, privacy rank 1)
- **Lattice-agnostic routing:** Echoes `envelope.effective_sensitivity` onto runtime descriptors so custom edition lattices (e.g., clinical `phi`) route cleanly without hardcoding domain levels in `services/ai`.
- **Prompt isolation & fixpoint output sanitization:** Wraps untrusted user text inside `<untrusted_input>...</untrusted_input>`, bounds upstream replies to 256 KiB, and runs a depth-limited (`<= 16`) fixpoint HTML/URL/scheme sanitizer at the `/v1/execute` boundary while preserving standalone numeric comparisons (`Potassium < 3.5`, `BP > 180`).
- **Operational controls:** Bounded concurrency semaphore (`AI_MAX_CONNECTIONS`), `MonthlyBudgetTracker` (`AI_MONTHLY_REQUEST_CAP` + `AI_BUDGET_DISABLED` kill switch), graceful `httpx.Client` cleanup in FastAPI lifespan, and health probes (`/health`, `/health/live`, `/health/ready`).

---

## Availability and limits

Compose uses `GET /health/live` for process liveness. `GET /health/ready` returns HTTP 503 if inference is disabled, the process has exhausted its budget or no healthy adapter is available. The monthly counter and replay cache are local to each process and reset on restart. See the [operator guide](../../docs/operations.md) to disable dispatch and verify the running configuration.

## Local Zero-Key Mock Upstream (`server.mock_upstream`)

Included for `--profile dev-ai`: listens on `:8080` on `ai_egress_internal` and returns schema-valid structured JSON completions so the full `app → ai → upstream` HTTP + HMAC + sanitizer pipeline runs locally without an external API key.

```bash
pytest tests/ai/test_ai_runtime.py
```
