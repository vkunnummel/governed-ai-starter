# `governed-metamodel` (`packages/metamodel/`)

Pure Python 3.12 **M2 metamodel kernel** (`pydantic>=2.0,<3.0` only — zero web, database, HTTP, or vendor dependencies).

`governed_metamodel` encodes the domain-neutral rules that **every** compliant governed AI application must satisfy, and ships an executable conformance battery (`assert_conforms()`) so editions prove those invariants in CI. A domain edition built on top is itself an executable M1 DSL composed of smaller DSLs (roles, data catalogue, regions, and AI pipelines).

---

## Modules

| File | Responsibility |
| --- | --- |
| `lattice.py` | Finite join-semilattice (`SensitivityLattice`) with acyclicity & unique-join verification, `dominates`, `can_flow`, `join`, `join_all`, `upper_closure`, `top`, and `default_lattice()`. |
| `data.py` | Declarative `FieldRef`, `TableSpec` (`plain`, `encrypted` in `{"text", "json", "bytes"}`, `secret`), and immutable `Catalogue` composition blocking AI access to `secret` columns. |
| `capabilities.py` | `StrictModel` (`extra="forbid", frozen=True`), `Authority` (`DETERMINISTIC`, `DRAFT`, `ADVISORY` — no write authority), `CapabilityRole` (`ASSISTANT`, `GUARDIAN`), `QualityTier` (`TINY < STANDARD < BASELINE`), and `AICapability`. |
| `roles.py` | `RoleCategory` (`OWNER`, `MANAGER`, `MANAGED`, `PARTICIPANT`), `RoleSpec`, and upward-closed `JurisdictionFloor` (`floor_locked_levels`, `allowed_regions`, `is_at_least_as_strict_as`). |
| `policy.py` | Server-only `BackendKind` (`LOCAL_SERVER`, `REGIONAL_CLOUD`, `NON_REGIONAL_CLOUD`), `KeyHolder` (`NONE`, `EGRESS_PROXY`), `BackendSpec` (with optional `destination_id` / `label`), `destination_fingerprint`, `ConsentRecord`, `DataContext`, fail-closed `compute_allowed_backends`, and zero-fallback `select_backend`. |
| `envelope.py` | Recursively frozen `SignedEnvelope` (including optional `destination_id`), canonical JSON HMAC-SHA256 `sign_envelope`, dual-secret `verify_envelope` (TTL ≤ 300s + clock skew), and `assert_backend_allowed`. |
| `pipeline.py` | Style B AI pipeline DSL: `DeterministicStep` (with short-circuit `Veto`), `AIStep` (with optional `input_keys` field projection), `HumanCheckpoint` (`PREVIEW_BEFORE_SEND` restricted strictly to `{prompt_key}`, `DRAFT_APPROVAL`), `Pipeline`, `PipelineRunner`, and zero-PII `ExecutionTrace`. |
| `spec.py` | `AppSpec`, `validate_spec`, and `assert_valid_spec` (enforces `MANAGED` isolation, secret-column blocking, post-preview `DeterministicStep` re-scrubber, guardian post-AI deterministic/human gate, and post-AI `DRAFT_APPROVAL`). |
| `conformance.py` | Reusable `run_conformance_suite` / `assert_conforms` battery verifying all policy, envelope, hostile-output, and canary-PII invariants (including multi-step dispatch verification). |
| `secret_files.py` | Shared fail-closed `SECRET_FILES` parser (`load_secret_files`) and identifier validator (`IDENT_RE`, `validate_ident`). |

---

## Testing

```bash
pytest tests/metamodel/test_metamodel.py
```

For full architectural rationale, see [`docs/metamodel-architecture.md`](../../docs/metamodel-architecture.md).
