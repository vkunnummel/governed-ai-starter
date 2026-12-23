## Summary
<!-- Briefly describe what this PR changes and why. -->

## Layer Impact
- [ ] `packages/metamodel` (M2 — pure, zero web/DB/deployment dependencies)
- [ ] `packages/core` (multi-tenant platform — never imports editions)
- [ ] `editions/starter` (reference M1 edition)
- [ ] `services/ai` / `services/ai-proxy` (edition-blind, database-free)
- [ ] `deploy` / `docs` / `tests`

## Checklist
- [ ] Preserves strict downward DAG (`metamodel -> core -> edition`) and Style B fail-closed defaults
- [ ] New migrations (if any) are forward-only; previously merged migrations remain immutable
- [ ] Source files stay within the 500-line per-file budget (`tests/test_clean_room.py`)
- [ ] Local checks pass (`./deploy/scripts/check.sh` or `ruff check` + `pytest`)
- [ ] Uses synthetic data only — no real credentials, secrets, or PII in code, tests, or screenshots
- [ ] Relevant documentation updated
