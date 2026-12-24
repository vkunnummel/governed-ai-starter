# Building Your Own Edition & Adding AI Capabilities

An edition is itself an **executable M1 DSL** composed of smaller DSLs (roles, data catalogue, regions, and Style B AI pipelines): the edition declares domain rules and workflows, `governed_core` enforces data protection and tenant boundaries, and `governed_metamodel` rejects invalid editions fail-closed at startup.

`editions/starter` is intentionally small (~350 lines of backend Python) so you can copy it and replace `notes` with your own domain in under an hour without modifying `packages/metamodel` or `packages/core`.

---

## 1. Anatomy of an Edition

Create `editions/<your_edition>/` with six small files:

1. **`rules.py`** — Map your domain roles onto M2 `RoleCategory` (`OWNER`, `MANAGER`, `MANAGED`, `PARTICIPANT`), declare edition permissions, and set workspace `Limits`.
   - At least one role must use `RoleCategory.OWNER` (with any domain name you choose, e.g. `"owner"`, `"org_owner"`, `"medical_director"`).
   - Non-owners cannot hold `Edition.owner_only_permissions` (`"delete_group"` is always owner-only; B2B editions may customize `owner_only_permissions` to delegate `"remove_members"` or `"undo_deletions"` to `MANAGER` admins).
   - `MANAGED` roles hold zero core or AI permissions, and optional `roster_permission` can hide `GET /api/v1/members` from external `PARTICIPANT` guests.
2. **`catalogue.py`** — Declare every edition `TableSpec` (`scope="tenant"` for FORCE RLS tables, or `scope="system"` for hashed device/OIDC lookup indexes), classifying every column as `plain`, `encrypted` (`text`/`json`/`bytes`), or `secret`. Every edition table marked `export=True` must bind an `export_scope` backed by a collector in `Edition.export.scopes`, and tenant tables cannot declare `external` as `default_sensitivity` (editions can only tighten sensitivity above Core's subject-derived floor). When multiple edition tables share an `export_scope`, startup checks verify that a collector is registered for that scope, not that it queries every table in it—cover multi-table collectors in your edition tests.
3. **`migrations/0001_<edition>.py`** — Forward-only Alembic migration with `branch_labels = ("<your_edition>",)` and `depends_on = "core_0001"`. Call `enable_tenant_rls("<table>")` and `grant_runtime("<table>")` on every tenant table. Point `alembic.ini`'s `version_locations` to `governed_core:migrations/versions %(here)s/editions/<your_edition>/migrations`.
4. **Feature routers & DB** — Always scope database access via `with db.connect(me["group_id"]) as c:` and encrypt/decrypt columns via `db.seal` / `db.unseal_row`. Note the boundary honestly: PostgreSQL `FORCE RLS` enforces tenant-to-tenant isolation, while within-tenant record visibility (such as private vs. shared rows) is enforced by the edition's queries and `resolve_entity` / `can_access` hooks.
5. **`edition.py`** — Assemble an `Edition(...)` object registering `roles`, `tables`, `routers`, `switches`, `trash_kinds`, `export`, `search`, optional `resolve_entity` (Seam B), `ai_capabilities`, and `ai_pipelines`.
6. **`main.py`** — Composition root calling `load_secret_files()` and `governed_core.app.create_app(settings, EDITION)`.

---

## 2. Customizing the Sensitivity Lattice & Regions

The default lattice (`external < public < personal < shared < restricted`) works out of the box, or you can define a domain-specific lattice on `Edition(lattice=..., lattice_levels=...)` — for example, a clinical workspace mapping `restricted` to `phi` and setting a 6-year (`2190`-day) audit retention region:

```python
from governed_core.regions import Region
from governed_core.registry import LatticeLevels
from governed_metamodel import SensitivityLattice

CLINICAL_LATTICE = SensitivityLattice(
    levels=frozenset({"external", "public", "clinician_note", "care_team", "phi"}),
    edges=frozenset({
        ("external", "public"),
        ("public", "clinician_note"),
        ("clinician_note", "care_team"),
        ("care_team", "phi"),
    }),
)

CLINICAL_LEVELS = LatticeLevels(
    external="external",
    personal="clinician_note",
    shared="care_team",
    restricted="phi",
)

HIPAA_REGION = Region(
    name="hipaa_us",
    activity_log_kept_days=2190,
    floor_locked_levels=frozenset({"phi"}),
)
```

Pass `lattice=CLINICAL_LATTICE, lattice_levels=CLINICAL_LEVELS, regions={"hipaa_us": HIPAA_REGION}` on your `Edition`. `lattice_levels` must rise monotonically in your lattice (`external < personal <= shared <= restricted`), with `restricted` floor-locked in the active region. Editions may add custom named regions that satisfy the baseline floor, but may never override Core's built-in regions (`strict_default`, `eu_example`, `multi_region`). Both `governed_core` and `services/ai` adapt automatically without a single change to core policy code!

---

## 3. Adding More AI Capabilities

`editions/starter/assistant/` demonstrates an **`ASSISTANT` (`Authority.DRAFT`)** capability. You can add additional `ASSISTANT` capabilities or **`GUARDIAN` (`Authority.ADVISORY` / `DETERMINISTIC`)** capabilities using the exact same pattern.

### Pattern A — Adding Another `ASSISTANT` Capability
1. Define a `StrictModel` output schema (unknown fields are rejected fail-closed).
2. Declare an `AICapability(role=CapabilityRole.ASSISTANT, authority=Authority.DRAFT, ...)`, listing every catalogue `FieldRef` it reads (secret columns are rejected at startup). Custom `required_consent_scope` identifiers (e.g. `"ai_clinical_notes"`) are automatically exposed on `/api/v1/me/ai-consent`.
3. Compose a Style B `Pipeline`:
   - `DeterministicStep` scrubber (redact names/identifiers)
   - `HumanCheckpoint(..., CheckpointKind.PREVIEW_BEFORE_SEND, prompt_key="...")`
   - `DeterministicStep` re-scrubber after `PREVIEW_BEFORE_SEND`. Document which fields can still contain personal details.
   - `AIStep` with `input_keys` limited to the fields the input builder needs
   - `HumanCheckpoint(..., CheckpointKind.DRAFT_APPROVAL)` (enforced at startup after the last `ASSISTANT` `AIStep`!)
4. Register both in `Edition(ai_capabilities=..., ai_pipelines=...)` and expose `preview` + `execute` routes calling `core_ai.run_preview` / `core_ai.run_execute(..., prompt_override=..., before_dispatch=...)`. Implement [single-use approval](../editions/starter/README.md#reviewing-an-ai-request) in the routes. Pipeline checkpoints alone cannot enforce review across separate HTTP requests.

### Pattern B — Adding a `GUARDIAN` Capability (External-Only Screening)
`GUARDIAN` capabilities screen external untrusted content (such as an external URL or imported document) before users consume it. M2 enforces three structural rules on every `GUARDIAN` capability:
- Must declare `external_only=True` and **zero** internal `FieldRef` inputs.
- Must hold `Authority.ADVISORY` or `Authority.DETERMINISTIC`.
- Every `GUARDIAN` pipeline must contain at least one `DeterministicStep` **and** must include a `DeterministicStep` or required `DRAFT_APPROVAL` `HumanCheckpoint` after its last `GUARDIAN` `AIStep` (deterministic rules or a human decide; AI only advises!).

```python
from governed_metamodel import (
    AICapability, AIStep, Authority, CapabilityRole,
    DeterministicStep, Pipeline, QualityTier, StrictModel, Veto,
)

class LinkReview(StrictModel):
    risk_summary: str
    flagged: bool

SCREEN_LINK_CAPABILITY = AICapability(
    id="screen_external_link",
    role=CapabilityRole.GUARDIAN,
    authority=Authority.ADVISORY,
    permission="screen_links",
    output_schema=LinkReview,
    external_only=True,
    required_quality=QualityTier.STANDARD,
    required_consent_scope="ai_guardian",
)

def deterministic_url_check(state):
    url = str(state.get("url", ""))
    if not url.startswith("https://"):
        return Veto(code="insecure_scheme", reason="Only HTTPS URLs are permitted")
    return {"checked_url": url}

def deterministic_verdict(state):
    advisory = state["advisory"]
    return {"allow_link": not advisory.flagged, "summary": advisory.risk_summary}

SCREEN_LINK_PIPELINE = Pipeline(
    id="guardian_screen_link",
    name="Screen an external link",
    steps=(
        DeterministicStep("url_policy", deterministic_url_check, "Deterministic URL checks"),
        AIStep(
            id="advise_risk",
            capability=SCREEN_LINK_CAPABILITY,
            input_builder=lambda s: {
                "task_kind": "structured_llm",
                "instruction": "Summarize potential safety concerns for this external page snippet.",
                "user_input": s["external_snippet"],
                "output_schema": LinkReview.model_json_schema(),
            },
            output_key="advisory",
        ),
        DeterministicStep("decide", deterministic_verdict, "Deterministic policy decision"),
    ),
)
```

Call `core_ai.run_execute(SCREEN_LINK_PIPELINE, ..., external_only=True)` (with `entities=()`). Because `external_only=True`, core guarantees no tenant rows can be attached to the request.

---

## 4. Verifying Your Edition in CI

Give each pipeline a positive test with synthetic identifiers. Put every canary in the initial state, choose a case that passes deterministic gates, and configure a backend eligible for the capability. The suite uses a capture executor, so it needs no provider key.

```python
from governed_core import ai as core_ai
from governed_core import registry
from governed_metamodel import assert_conforms

def test_edition_conforms():
    backends = core_ai.default_backends(ed=YOUR_EDITION)
    spec = registry.to_metamodel_spec(YOUR_EDITION, backends=backends)
    assert_conforms(
        spec,
        canary_inputs={
            "your_pipeline_id": (
                {"title": "Review with Alice-Canary-42", "member_names": ("Alice-Canary-42",)},
                ("Alice-Canary-42",),
            ),
        },
    )
```

### Pipelines with multiple AI steps

The suite checks that each AI step sent a request, scans the decoded envelopes for the canaries, and verifies that the final step rejects hostile output without leaking it to the trace. For a pipeline with multiple AI steps, pass a schema-valid synthetic response for each intermediate AI step, keyed by pipeline ID and step ID. For example, a two-step pipeline could supply this additional keyword argument to `assert_conforms` if its first step returns an items list.

```python
canary_step_outputs={("notes_suggest_actions", "draft"): {"items": ["Confirm venue"]}}
```

Test a veto or missing consent separately with `PipelineRunner`. Assert both the expected status and an empty list of recorded requests. A canary run with no outbound request fails because it gives no evidence about the contents of a request.

---

## 5. Swapping or Extending Authentication (Seam A)

`governed_core.deps` decouples `sessions` (`__Host-` cookies, idle/absolute timeouts, RLS tenant resolution) from how a user proves identity:
- The starter ships with `scrypt2` passphrases (`Edition(passphrase_auth_enabled=True)`) for zero-config local runs.
- Editions using an external OIDC/SAML provider set `passphrase_auth_enabled=False` (and `APP_COOKIE_SAMESITE=lax` if receiving cross-site OIDC redirects), declare any provider state/subject tables in their own `catalogue.py` (`scope="system"`), and call `deps.start_session(...)` on callback.
- Editions serving shared-device / kiosk / supervised environments can add a paired-device + PIN router that mints the exact same core sessions without altering tenant RLS, encryption, or AI governance.
