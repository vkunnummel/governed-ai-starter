# Contributing to `governed-ai-starter`

First time here? Try the [two-editor demo](docs/demo.md) from a clean checkout. Please share your OS, Compose version and the first step where the result differed from the guide. Omit credentials, workspace IDs and note contents.

## Local Checks

Run the full check suite before opening a pull request:

```bash
./deploy/scripts/check.sh
```

CI verifies:
1. `ruff check` across all packages, editions, services, and tests.
2. Full `pytest` suite including `governed_metamodel.assert_conforms()` with canary PII, AST layer boundary tests, and 500-line file size budgets.
3. Static security analysis (`bandit` and `pip-audit`).
4. Hardened non-root Docker image builds for `app`, `services/ai`, and `services/ai-proxy`.

## Architectural Rules

- **Strict downward DAG:** `governed_metamodel` has zero web/DB/vendor dependencies; `governed_core` never imports any edition; `services/ai` is edition-blind and database-free.
- **Fail-closed defaults:** New capabilities are off by default, never grant AI access to `MANAGED` roles, and never perform autonomous database writes.
- **Keep files focused:** Maintain the 500-line per-file size budget across source files.
- **Apache-2.0 contributions:** Contributions are licensed under the Apache License, Version 2.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).
