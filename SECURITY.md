# Security Architecture & Policy

## Built-In Security Controls

- **Tenant isolation:** All tenant tables enforce PostgreSQL `ENABLE + FORCE ROW LEVEL SECURITY` under least-privilege `app_runtime` (`NOSUPERUSER NOBYPASSRLS`). Only the one-shot `migrate` container holds `app_owner` credentials.
- **Encryption at rest:** Versioned AES-256-GCM (`DATA_KEYS`) with AAD binding ciphertexts to `<table>.<column>|<group_uuid>|<row_uuid>`. Separate `LOOKUP_KEY` for HMAC lookup digests and `scrypt2` passphrase peppering.
- **Web hardening:** `__Host-` cookie prefixes over HTTPS (`CookiePrefixes`), `X-Requested-With` CSRF header on `/api/*` writes, strict CSP (`object-src 'none'`, `frame-ancestors 'none'`), `TrustedHostMiddleware`, DB-backed exponential lockouts and rate windows, and query-string stripping on access logs.
- **AI isolation:** Provider API keys live solely inside `services/ai-proxy` (`ai_provider_key`) and are forbidden by startup check in `services/ai`. `services/ai` runs on `internal: true` Docker networks with zero internet access, verifies canonical HMAC-SHA256 `SignedEnvelope`s + `ReplayCache` + `assert_backend_allowed`, wraps input in `<untrusted_input>`, and strips HTML/URLs before `StrictModel` validation.

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities. Report vulnerabilities privately via GitHub Security Advisories on the repository with reproduction steps and impact details.
