# Config-Only Credential-Injecting Egress Proxy (`services/ai-proxy/`)

Minimal, non-root **nginx** (`nginxinc/nginx-unprivileged:alpine`) sidecar that is the **sole component** holding the upstream LLM provider API key (`ai_provider_key`) and the **only AI-plane container** attached to an outbound internet network (`ai_egress_wan`).

---

## Why Isolate Credentials in a Config-Only Proxy?

If the application process or Python AI runtime is compromised via a dependency bug or prompt-driven exploit, an attacker still **cannot read or exfiltrate the provider API key** and **cannot redirect outbound HTTPS requests** to an arbitrary host.

---

## Hardening Controls (`nginx.conf.template` & `entrypoint.sh`)

- **Host pinning:** Requires explicit `UPSTREAM_HOST` present in `ALLOWED_UPSTREAM_HOSTS`; refuses startup on any mismatch or invalid hostname.
- **Zero-leak key injection:** Reads `UPSTREAM_API_KEY_FILE` inside `awk` during container boot to render `/tmp/nginx/nginx.conf` (`umask 077`), keeping the secret out of process command lines and runtime env vars.
- **Strict request surface:**
  - `GET /health` → `200 ok`
  - `POST /v1/chat/completions` → proxied upstream; every other method/path returns `404`/`405`.
  - Query strings rejected (`if ($args != "") { return 400; }`).
- **Header & TLS isolation:**
  - `proxy_pass_request_headers off;` — strips all incoming headers from `services/ai` and injects only `Host`, `Content-Type: application/json`, `Accept: application/json`, and `Authorization: Bearer <key>`.
  - `proxy_redirect off;`, `proxy_max_temp_file_size 0;`, `server_tokens off;`.
  - `proxy_ssl_verify on;`, `proxy_ssl_server_name on;`, `proxy_ssl_protocols TLSv1.2 TLSv1.3;`.
- **Container hardening:** Non-root UID `101`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit: 128m`, `pids_limit: 64`.
