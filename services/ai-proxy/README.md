# Config-Only Credential-Injecting Egress Proxy (`services/ai-proxy/`)

Minimal, non-root **nginx** (`nginx:1.27-alpine`) sidecar that is the **sole component** holding the upstream LLM provider API key (`ai_provider_key`) and the **only AI-plane container** attached to an outbound internet network (`ai_egress_wan`).

---

## Why Isolate Credentials in a Config-Only Proxy?

The proxy keeps the upstream key out of the app and AI service. Configure [regional deployment approval](../../docs/ai-destinations.md#approve-a-regional-deployment) before starting it. The startup check matches the approval to the configured endpoint, deployment, region and model. The AI service remains responsible for constructing the JSON body with the approved model.

---

## Hardening Controls (`nginx.conf.template` & `entrypoint.sh`)

- **Host pinning:** Requires explicit `UPSTREAM_HOST` present in `ALLOWED_UPSTREAM_HOSTS`; refuses startup on any mismatch or invalid hostname.
- **Zero-leak key injection:** Reads `UPSTREAM_API_KEY_FILE` inside `awk` during container boot to render `/tmp/nginx.conf` (`umask 077`), keeping the secret out of process command lines and runtime env vars.
- **Strict request surface:**
  - `GET /health` returns the configured `X-Governed-Route` header.
  - `POST /v1/chat/completions` requires the matching route header. A mismatch returns HTTP 403 before forwarding.
  - Query strings rejected (`if ($args != "") { return 400; }`).
- **Header & TLS isolation:**
  - `proxy_pass_request_headers off;` — strips all incoming headers from `services/ai` and injects only `Host`, `Content-Type: application/json`, `Accept: application/json`, and `Authorization: Bearer <key>`.
  - `proxy_redirect off;`, `proxy_max_temp_file_size 0;`, `server_tokens off;`.
  - `proxy_ssl_verify on;`, `proxy_ssl_server_name on;`, `proxy_ssl_protocols TLSv1.2 TLSv1.3;`.
- **Container hardening:** Non-root UID `101`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit: 128m`, `pids_limit: 64`.
