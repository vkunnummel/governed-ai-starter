"""Conformance, pipeline, and multi-edition modularity tests (Starter + Clinical PHI + B2B OIDC)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from governed_core import ai as core_ai
from governed_core import app as core_app
from governed_core import regions, registry, tokens
from governed_core.regions import Region
from governed_core.registry import Edition, Export, LatticeLevels, Limits, Role
from governed_core.settings import Settings
from governed_metamodel import (
    PERSONAL,
    AICapability,
    AIStep,
    Authority,
    CapabilityRole,
    CheckpointKind,
    ConsentRecord,
    DataContext,
    DeterministicStep,
    FieldRef,
    HumanCheckpoint,
    Pipeline,
    PipelineRunner,
    QualityTier,
    SensitivityLattice,
    SignedEnvelope,
    StepStatus,
    StrictModel,
    TableSpec,
    Veto,
    assert_conforms,
)
from starter.assistant.pipelines import SUGGEST_ACTIONS_PIPELINE, ActionItemsDraft
from starter.edition import EDITION as STARTER
from starter.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_starter_edition_passes_full_m2_conformance_across_server_tiers(monkeypatch):
    monkeypatch.setenv("AI_EGRESS_PROXY_URL", "http://mock-llm:8080")
    monkeypatch.setenv("AI_LOCAL_SERVER_ENABLED", "1")
    monkeypatch.setenv("AI_NON_REGIONAL_ENABLED", "1")

    for region_name in ("strict_default", "eu_example", "multi_region"):
        reg = regions.install(region_name)
        backends = core_ai.default_backends(reg, ed=STARTER)
        assert {b.id for b in backends} == {"local_vllm", f"regional_{region_name}", "non_regional_cloud"}
        registry.install(STARTER, backends=backends, active_region=reg)
        spec = registry.to_metamodel_spec(STARTER, backends=backends, active_region=reg)

        report = assert_conforms(
            spec,
            canary_inputs={
                "starter_suggest_actions": (
                    {
                        "title": "Plan launch with Alice-Canary-77",
                        "body": "Coordinate with Acme-Workspace-88 and Bob-Canary-99",
                        "member_names": ("Alice-Canary-77", "Bob-Canary-99"),
                        "group_name": "Acme-Workspace-88",
                    },
                    ("Alice-Canary-77", "Bob-Canary-99", "Acme-Workspace-88"),
                ),
            },
        )
        assert report.passed and report.checks_run >= 12


def test_starter_pipeline_preview_rescrub_narrowing_and_draft_approval(monkeypatch):
    monkeypatch.setenv("AI_EGRESS_PROXY_URL", "http://mock-llm:8080")
    monkeypatch.setenv("AI_LOCAL_SERVER_ENABLED", "1")
    reg = regions.install("strict_default")
    backends = core_ai.default_backends(reg, ed=STARTER)
    registry.install(STARTER, backends=backends, active_region=reg)
    spec = registry.to_metamodel_spec(STARTER, backends=backends, active_region=reg)

    seen_envelopes: list[SignedEnvelope] = []

    class FakeExecutor:
        def execute(self, envelope: SignedEnvelope, backend):
            seen_envelopes.append(envelope)
            return (
                backend.id,
                {
                    "action_items": ["Define acceptance criteria", "Schedule kickoff review"],
                    "summary": "Two starter tasks for this note.",
                },
            )

    runner = PipelineRunner(spec, FakeExecutor(), "test-hmac-secret-0123456789abcdef")
    ctx = DataContext("u1", "owner", frozenset({"u1"}), frozenset({PERSONAL}))
    consents = [ConsentRecord("u1", "ai_assistant", granted=True)]
    initial = {
        "title": "Release prep with Dana",
        "body": "Ask Dana to verify Northstar workspace docs",
        "member_names": ("Dana",),
        "group_name": "Northstar",
    }

    # Step 1: Preview pauses before AI execution and strips names.
    p_res = runner.run(SUGGEST_ACTIONS_PIPELINE, initial, ctx, consents)
    assert p_res.status == StepStatus.PAUSED
    assert p_res.paused_at == "preview"
    assert "Dana" not in p_res.state["scrubbed_prompt"]
    assert "Northstar" not in p_res.state["scrubbed_prompt"]
    assert not seen_envelopes

    # Step 2: Re-typing "Dana" in preview override is re-scrubbed by Step 3,
    # and narrowing to regional_strict_default signs ONLY regional_strict_default into the envelope!
    def _approve_preview_stop_draft(cp, _st):
        if cp.id == "preview":
            return {"scrubbed_prompt": "Remind Dana about Northstar checklist"}
        return None

    denied = runner.run(
        SUGGEST_ACTIONS_PIPELINE, initial, ctx, (), checkpoint_handler=_approve_preview_stop_draft
    )
    assert denied.status == StepStatus.UNAVAILABLE
    assert not seen_envelopes

    step = next(s for s in SUGGEST_ACTIONS_PIPELINE.steps if isinstance(s, AIStep))

    def projected_input(state):
        assert set(state) == {"scrubbed_prompt"}
        return step.input_builder(state)

    pipeline = replace(SUGGEST_ACTIONS_PIPELINE, steps=tuple(
        replace(s, input_builder=projected_input) if s is step else s for s in SUGGEST_ACTIONS_PIPELINE.steps
    ))
    e_res = runner.run(
        pipeline,
        initial,
        ctx,
        consents,
        checkpoint_handler=_approve_preview_stop_draft,
        policy_narrower=lambda _cap, _ctx, allowed: allowed & frozenset({"regional_strict_default"}),
    )
    assert e_res.status == StepStatus.PAUSED
    assert e_res.paused_at == "approve_draft"
    assert len(seen_envelopes) == 1
    assert seen_envelopes[0].allowed_backends == ("regional_strict_default",)
    assert "Dana" not in seen_envelopes[0].payload["user_input"]
    assert "Northstar" not in seen_envelopes[0].payload["user_input"]
    assert e_res.trace.backends_used == ("regional_strict_default",)
    assert isinstance(e_res.state["draft"], ActionItemsDraft)
    assert len(e_res.state["draft"].action_items) == 2


def test_clinical_edition_custom_lattice_hipaa_retention_and_guardian_conformance(monkeypatch):
    """Prove governed_core instantiates a regulated Clinical Edition (PHI lattice + GUARDIAN + 6yr retention)."""
    monkeypatch.setenv("AI_NON_REGIONAL_ENABLED", "1")

    monkeypatch.setenv("AI_EGRESS_PROXY_URL", "http://mock-llm:8080")
    clinical_lattice = SensitivityLattice(
        levels=frozenset({"external", "public", "clinician_note", "care_team", "phi"}),
        edges=frozenset({
            ("external", "public"),
            ("public", "clinician_note"),
            ("clinician_note", "care_team"),
            ("care_team", "phi"),
        }),
    )
    clinical_levels = LatticeLevels(
        external="external",
        personal="clinician_note",
        shared="care_team",
        restricted="phi",
    )
    hipaa_region = Region(
        name="hipaa_us",
        activity_log_kept_days=2190,  # 6-year HIPAA audit log retention
        floor_locked_levels=frozenset({"phi"}),
    )

    class ChartDraft(StrictModel):
        follow_up: tuple[str, ...]

    class LinkAdvisory(StrictModel):
        safe: bool
        note: str = ""

    chart_cap = AICapability(
        id="draft_chart_followup",
        role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        permission="use_clinical_ai",
        output_schema=ChartDraft,
        inputs=(FieldRef("encounters", "clinical_summary"),),
        required_quality=QualityTier.BASELINE,
        required_consent_scope="ai_clinical_notes",
    )
    link_cap = AICapability(
        id="screen_reference_link",
        role=CapabilityRole.GUARDIAN,
        authority=Authority.ADVISORY,
        permission="screen_links",
        output_schema=LinkAdvisory,
        external_only=True,
        required_quality=QualityTier.STANDARD,
        required_consent_scope="ai_guardian",
    )

    def _scrub_patient(st):
        txt = str(st.get("summary", ""))
        for n in st.get("patient_names", ()):
            txt = txt.replace(n, "[PATIENT]")
        return {"prompt": txt}

    def _rescrub_patient(st):
        txt = str(st.get("prompt", ""))
        for n in st.get("patient_names", ()):
            txt = txt.replace(n, "[PATIENT]")
        return {"prompt": txt}

    def _url_gate(st):
        url = str(st.get("url", ""))
        if not url.startswith("https://"):
            return Veto(code="insecure_url", reason="HTTPS required")
        return {"checked_url": url}

    chart_pipe = Pipeline(
        id="clinical_followup",
        name="Draft chart follow-up",
        steps=(
            DeterministicStep("scrub", _scrub_patient, "Redact patient identifiers"),
            HumanCheckpoint("preview", CheckpointKind.PREVIEW_BEFORE_SEND, prompt_key="prompt"),
            DeterministicStep("rescrub", _rescrub_patient, "Re-scrub edited prompt"),
            AIStep("draft", chart_cap, lambda s: {"prompt": s["prompt"]}, "draft"),
            HumanCheckpoint("approve", CheckpointKind.DRAFT_APPROVAL, prompt_key="draft"),
        ),
    )
    guardian_pipe = Pipeline(
        id="clinical_link_guardian",
        name="Screen external medical link",
        steps=(
            DeterministicStep("https_only", _url_gate, "Enforce HTTPS"),
            AIStep("advise", link_cap, lambda s: {"url": s["checked_url"]}, "advisory"),
            DeterministicStep("decide", lambda s: {"allow": True}, "Final deterministic policy decision"),
        ),
    )

    clinical_ed = Edition(
        name="clinical",
        group_type="clinic",
        roles=(
            Role(
                "medical_director",
                registry.OWNER,
                registry.CORE_PERMISSIONS | frozenset({"use_clinical_ai", "screen_links"}),
            ),
            Role("clinician", registry.MANAGER, frozenset({"export_data", "use_clinical_ai", "screen_links"})),
            Role("patient", registry.MANAGED, frozenset()),
        ),
        permissions=frozenset({"use_clinical_ai", "screen_links"}),
        lattice=clinical_lattice,
        lattice_levels=clinical_levels,
        regions={"hipaa_us": hipaa_region},
        tables={
            "encounters": TableSpec(
                name="encounters",
                scope="tenant",
                purpose="Encrypted patient encounter summaries",
                plain=("id", "group_id", "clinician_id"),
                encrypted={"clinical_summary": "text"},
                owner_column="clinician_id",
                export=True,
                export_scope="encounters",
                default_sensitivity="phi",
            ),
        },
        export=Export(scopes={"encounters": lambda _c, _m: []}),
        ai_capabilities=(chart_cap, link_cap),
        ai_pipelines=(chart_pipe, guardian_pipe),
    )

    app = core_app.create_app(
        Settings(edition="clinical", region="hipaa_us"),
        clinical_ed,
        skip_db_startup_check=True,
    )
    assert app.title == "governed-core (clinical)"
    assert "ai_clinical_notes" in core_ai.allowed_scopes()
    assert clinical_ed.owner_role == "medical_director"

    backends = core_ai.default_backends(hipaa_region, ed=clinical_ed)
    spec = registry.to_metamodel_spec(clinical_ed, backends=backends, active_region=hipaa_region)
    report = assert_conforms(
        spec,
        canary_inputs={
            "clinical_followup": (
                {"summary": "Follow up with Patient-Canary-101", "patient_names": ("Patient-Canary-101",)},
                ("Patient-Canary-101",),
            ),
            "clinical_link_guardian": (
                {"url": "https://journal.example.org/study", "private_note": "Patient-Canary-102"},
                ("Patient-Canary-102",),
            ),
        },
    )
    assert report.passed


def test_b2b_edition_delegated_admin_oidc_system_table_and_guest_participant():
    """Prove governed_core supports B2B custom OWNER roles, delegated MANAGER perms, PARTICIPANT guests, and OIDC system tables."""
    b2b_ed = Edition(
        name="b2b_projects",
        group_type="organization",
        owner_only_permissions=frozenset({"delete_group"}),
        roster_permission="view_roster",
        passphrase_auth_enabled=False,
        limits=Limits(max_members=500, max_managed=0),
        roles=(
            Role("org_owner", registry.OWNER, registry.CORE_PERMISSIONS | frozenset({"view_roster"})),
            Role(
                "org_admin",
                registry.MANAGER,
                frozenset({"manage_members", "remove_members", "undo_deletions", "manage_settings", "view_roster"}),
            ),
            Role("external_contractor", registry.PARTICIPANT, frozenset()),
        ),
        permissions=frozenset({"view_roster"}),
        tables={
            "oidc_states": TableSpec(
                name="oidc_states",
                scope="system",
                purpose="Short-lived OIDC PKCE state nonces",
                plain=("provider", "expires_at"),
                secret=("state_hash", "verifier"),
                export=False,
                kept="10 minutes",
            ),
        },
    )
    app = core_app.create_app(
        Settings(edition="b2b_projects", cookie_samesite="lax"),
        b2b_ed,
        skip_db_startup_check=True,
    )
    assert app.title == "governed-core (b2b_projects)"
    assert b2b_ed.owner_role == "org_owner"
    # Edition-declared system token table works seamlessly with core tokens validator!
    assert tokens._validated_columns("oidc_states", ["state_hash", "provider"]) == ("state_hash", "provider")


def _collect_route_paths(app) -> set[str]:
    paths: set[str] = set()
    for route in app.routes:
        if path := getattr(route, "path", None):
            paths.add(path)
        nested = getattr(route, "original_router", None)
        if nested is not None:
            ctx = getattr(route, "include_context", None)
            prefix = getattr(ctx, "prefix", "") if ctx is not None else ""
            for sub in getattr(nested, "routes", ()):
                if sub_path := getattr(sub, "path", None):
                    paths.add(f"{prefix}{sub_path}")
    return paths


def test_starter_app_creates_cleanly_with_security_defaults():
    settings = Settings(
        edition="starter",
        region="strict_default",
        client_dir=(REPO_ROOT / "editions/starter/client").resolve(),
    )
    app = create_app(settings, skip_db_startup_check=True)
    assert app.openapi_url is None
    assert app.docs_url is None
    route_paths = _collect_route_paths(app)
    assert "/health" in route_paths
    assert "/api/v1/privacy" in route_paths
    assert "/api/v1/notes" in route_paths
    assert "/api/v1/notes/{note_id}/assistant/actions/preview" in route_paths
    assert "/api/v1/notes/{note_id}/assistant/actions/execute" in route_paths


def test_postgres_rls_and_startup_safety_check(starter_db):
    starter_db.check_safe_to_run()
