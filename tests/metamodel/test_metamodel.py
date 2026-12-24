"""Tests for governed_metamodel: lattice, catalogue, server policy solver, envelopes, pipelines, conformance."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest
from governed_metamodel import (
    EXTERNAL,
    PERSONAL,
    RESTRICTED,
    SHARED,
    AICapability,
    AIStep,
    AppSpec,
    Authority,
    BackendKind,
    BackendNotAllowedError,
    BackendSpec,
    CapabilityRole,
    Catalogue,
    CheckpointKind,
    ConsentRecord,
    DataContext,
    DeterministicStep,
    EnvelopeError,
    EnvelopeExpiredError,
    EnvelopeSignatureError,
    FieldRef,
    HumanCheckpoint,
    JurisdictionFloor,
    KeyHolder,
    Pipeline,
    PipelineRunner,
    QualityTier,
    RoleCategory,
    RoleSpec,
    SensitivityLattice,
    SignedEnvelope,
    SpecError,
    StepStatus,
    StrictModel,
    TableSpec,
    Veto,
    assert_backend_allowed,
    assert_conforms,
    assert_valid_spec,
    compute_allowed_backends,
    default_lattice,
    select_backend,
    sign_envelope,
    validate_spec,
    verify_envelope,
)


class ActionItemsDraft(StrictModel):
    items: tuple[str, ...]
    summary: str = ""


class ContentScreening(StrictModel):
    flagged: bool
    reason: str = ""


def _build_reference_spec() -> AppSpec:
    lattice = default_lattice()
    catalogue = Catalogue.from_tables(
        [
            TableSpec(
                name="members",
                scope="tenant",
                purpose="Workspace members",
                plain=("id", "group_id", "role"),
                encrypted={"display_name": "text"},
                secret=("passphrase_hash",),
                owner_column="id",
                export=True,
                export_scope="tenant",
            ),
            TableSpec(
                name="notes",
                scope="tenant",
                purpose="Encrypted workspace notes",
                plain=("id", "group_id", "owner_id", "visibility"),
                encrypted={"title": "text", "body": "text"},
                owner_column="owner_id",
                export=True,
                export_scope="notes",
            ),
        ],
        export_scopes=("tenant", "notes"),
    )
    roles = {
        "owner": RoleSpec("owner", RoleCategory.OWNER, frozenset({"use_assistant", "screen_external"})),
        "editor": RoleSpec("editor", RoleCategory.MANAGER, frozenset({"use_assistant"})),
        "managed": RoleSpec("managed", RoleCategory.MANAGED, frozenset()),
    }
    floor = JurisdictionFloor(region_id="region_a", floor_locked_levels=frozenset({RESTRICTED}))
    backends = (
        BackendSpec(
            id="local_vllm",
            kind=BackendKind.LOCAL_SERVER,
            region="region_a",
            key_holder=KeyHolder.NONE,
            max_sensitivity=RESTRICTED,
            quality_tier=QualityTier.STANDARD,
            privacy_rank=4,
            cost_rank=0,
        ),
        BackendSpec(
            id="regional_primary",
            kind=BackendKind.REGIONAL_CLOUD,
            region="region_a",
            key_holder=KeyHolder.EGRESS_PROXY,
            max_sensitivity=RESTRICTED,
            quality_tier=QualityTier.BASELINE,
            privacy_rank=3,
            cost_rank=2,
        ),
        BackendSpec(
            id="non_regional_cloud",
            kind=BackendKind.NON_REGIONAL_CLOUD,
            region=None,
            key_holder=KeyHolder.EGRESS_PROXY,
            max_sensitivity=SHARED,
            quality_tier=QualityTier.BASELINE,
            privacy_rank=1,
            cost_rank=3,
            requires_non_regional_consent=True,
        ),
    )
    assist_cap = AICapability(
        id="suggest_actions",
        role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        permission="use_assistant",
        output_schema=ActionItemsDraft,
        inputs=(FieldRef("notes", "title"), FieldRef("notes", "body")),
        required_quality=QualityTier.STANDARD,
        required_consent_scope="ai_assistant",
    )
    guardian_cap = AICapability(
        id="screen_url",
        role=CapabilityRole.GUARDIAN,
        authority=Authority.ADVISORY,
        permission="screen_external",
        output_schema=ContentScreening,
        external_only=True,
        required_quality=QualityTier.STANDARD,
        required_consent_scope="ai_guardian",
    )

    def _scrub_key(key: str):
        def _fn(state):
            text = str(state.get(key, ""))
            for name in state.get("member_names", ()):
                text = text.replace(name, "[MEMBER]")
            return {"scrubbed_prompt": text}

        return _fn

    def check_url_blocklist(state):
        url = str(state.get("url", ""))
        if "blocked.invalid" in url:
            return Veto(code="blocked_domain", reason="Domain is on deterministic blocklist")
        return {"clean_url": url}

    assist_pipe = Pipeline(
        id="notes_suggest_actions",
        name="Suggest action items",
        steps=(
            DeterministicStep("scrub", _scrub_key("raw_text"), "Remove member names"),
            HumanCheckpoint("preview", CheckpointKind.PREVIEW_BEFORE_SEND, prompt_key="scrubbed_prompt"),
            DeterministicStep("rescrub", _scrub_key("scrubbed_prompt"), "Re-scrub edited preview prompt"),
            AIStep("draft", assist_cap, lambda s: {"prompt": s["scrubbed_prompt"]}, "draft"),
            HumanCheckpoint("approve", CheckpointKind.DRAFT_APPROVAL, prompt_key="draft"),
        ),
    )
    guardian_pipe = Pipeline(
        id="external_url_screen",
        name="Screen external URL",
        steps=(
            DeterministicStep("blocklist", check_url_blocklist, "Deterministic domain check"),
            AIStep("advise", guardian_cap, lambda s: {"url": s["clean_url"]}, "advisory"),
            DeterministicStep("decide", lambda s: {"verdict": s.get("advisory")}, "Final deterministic decision"),
        ),
    )
    return AppSpec(
        name="reference",
        lattice=lattice,
        catalogue=catalogue,
        roles=roles,
        floor=floor,
        backends=backends,
        capabilities=(assist_cap, guardian_cap),
        pipelines=(assist_pipe, guardian_pipe),
    )


def test_lattice_chain_and_diamond():
    lat = default_lattice()
    assert lat.dominates(RESTRICTED, PERSONAL)
    assert not lat.can_flow(RESTRICTED, SHARED)
    assert lat.join(PERSONAL, RESTRICTED) == RESTRICTED
    assert lat.top() == RESTRICTED

    diamond = SensitivityLattice(
        levels=frozenset({"low", "a", "b", "high"}),
        edges=frozenset({("low", "a"), ("low", "b"), ("a", "high"), ("b", "high")}),
    )
    assert diamond.join("a", "b") == "high"
    with pytest.raises(ValueError, match="cycle"):
        SensitivityLattice(levels=frozenset({"a", "b"}), edges=frozenset({("a", "b"), ("b", "a")}))


def test_catalogue_secret_columns_and_validation():
    t1 = TableSpec("users", "tenant", "Users", plain=("id",), secret=("password_hash",), export=False)
    t2 = TableSpec("docs", "tenant", "Docs", plain=("id",), encrypted={"body": "text"}, export=True, export_scope="docs")
    c = Catalogue.compose(Catalogue.from_tables([t1]), Catalogue.from_tables([t2], ("docs",)))
    assert not c.is_ai_readable(FieldRef("users", "password_hash"))
    assert c.is_ai_readable(FieldRef("docs", "body"))
    with pytest.raises(ValueError, match="duplicate"):
        Catalogue.compose(Catalogue.from_tables([t1]), Catalogue.from_tables([t1]))
    with pytest.raises(ValueError, match="invalid encrypted kind"):
        TableSpec("bad", "tenant", "Bad", encrypted={"x": "blob"}, export=False)
    with pytest.raises(ValueError, match="scope"):
        TableSpec("bad", "global", "Bad", plain=("id",), export=False)


def test_backend_spec_key_isolation_and_jurisdiction_floor_strictness():
    with pytest.raises(ValueError, match="EGRESS_PROXY"):
        BackendSpec("bad_cloud", BackendKind.REGIONAL_CLOUD, "eu", KeyHolder.NONE, RESTRICTED, QualityTier.BASELINE, 3, 1)
    with pytest.raises(ValueError, match="requires_non_regional_consent"):
        BackendSpec(
            "bad_nr", BackendKind.NON_REGIONAL_CLOUD, None, KeyHolder.EGRESS_PROXY,
            SHARED, QualityTier.BASELINE, 1, 1, requires_non_regional_consent=False,
        )

    generic_base = JurisdictionFloor("baseline", frozenset({RESTRICTED}))
    multi = JurisdictionFloor("multi_region", frozenset({RESTRICTED}), frozenset({"multi_region", "eu"}))
    assert multi.is_at_least_as_strict_as(generic_base)

    pinned_eu = JurisdictionFloor("eu", frozenset({RESTRICTED}), frozenset({"eu", "eea"}))
    assert JurisdictionFloor("eu", frozenset({RESTRICTED}), frozenset({"eu"})).is_at_least_as_strict_as(pinned_eu)
    assert not JurisdictionFloor("eu", frozenset({RESTRICTED}), frozenset({"eu", "us"})).is_at_least_as_strict_as(pinned_eu)


def test_policy_solver_floor_lock_unanimous_co_subjects_and_monotonic():
    spec = _build_reference_spec()
    cap = spec.capabilities[0]
    solve = lambda ctx, cons: compute_allowed_backends(  # noqa: E731
        lattice=spec.lattice, floor=spec.floor, roles=spec.roles,
        backends=spec.backends, capability=cap, context=ctx, consents=cons,
    )

    # M-05: Missing co-subject consent on floor-locked RESTRICTED data still denies all backends!
    ctx_res = DataContext("u1", "owner", frozenset({"u1", "u2"}), frozenset({RESTRICTED}))
    assert not solve(ctx_res, [ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True)]).allowed_backends

    consents_all = [
        ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True),
        ConsentRecord("u2", "ai_assistant", granted=True, allow_non_regional=True),
    ]
    dec = solve(ctx_res, consents_all)
    assert dec.allowed_backends == frozenset({"local_vllm", "regional_primary"})
    assert dec.reasons["non_regional_cloud"] == "sensitivity_exceeds_backend"

    # Non-consentable MANAGED subject alongside consenting u1 allows local + regional only.
    ctx_m = DataContext("u1", "owner", frozenset({"u1", "m1"}), frozenset({RESTRICTED}), consentable_subject_ids=frozenset({"u1"}))
    assert solve(ctx_m, [ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True)]).allowed_backends == frozenset(
        {"local_vllm", "regional_primary"}
    )

    # Shared data allows non_regional_cloud ONLY with unanimous allow_non_regional.
    ctx_shared = DataContext("u1", "owner", frozenset({"u1", "u2"}), frozenset({SHARED}))
    partial = [
        ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True),
        ConsentRecord("u2", "ai_assistant", granted=True, allow_non_regional=False),
    ]
    dec_partial = solve(ctx_shared, partial)
    assert dec_partial.allowed_backends == frozenset({"local_vllm", "regional_primary"})
    assert dec_partial.reasons["non_regional_cloud"] == "unanimous_non_regional_consent_required"

    dec_full = solve(ctx_shared, consents_all)
    assert dec_full.allowed_backends == frozenset({"local_vllm", "regional_primary", "non_regional_cloud"})

    # Fail-closed duplicate consent merge: denial overrides grant.
    dup = [
        ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True),
        ConsentRecord("u1", "ai_assistant", granted=False, allow_non_regional=False),
    ]
    assert not solve(DataContext("u1", "owner", frozenset({"u1"}), frozenset({PERSONAL})), dup).allowed_backends

    # select_backend prefers privacy_rank (local_vllm > regional_primary > non_regional_cloud)
    # and respects quality_tier (BASELINE skips local_vllm STANDARD -> picks regional_primary).
    assert select_backend(spec.backends, dec_full.allowed_backends, QualityTier.STANDARD).id == "local_vllm"
    assert select_backend(spec.backends, dec_full.allowed_backends, QualityTier.BASELINE).id == "regional_primary"
    assert select_backend(spec.backends, frozenset({"regional_primary"}), QualityTier.STANDARD, available_ids=frozenset()) is None


def test_signed_envelope_security():
    s1 = "secret-one-0123456789abcdef"
    s2 = "secret-two-0123456789abcdef"
    env = sign_envelope(
        capability_id="suggest_actions",
        capability_role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        required_quality=QualityTier.BASELINE,
        effective_sensitivity=RESTRICTED,
        allowed_backends=("regional_primary",),
        payload={"prompt": "clean", "nested": {"k": [1, 2]}},
        secret=s1,
        now=1_700_000_000,
        ttl_seconds=60,
    )
    verify_envelope(env, [s2, s1], now=1_700_000_010)
    assert_backend_allowed(env, "regional_primary")
    assert env.unfrozen_payload() == {"prompt": "clean", "nested": {"k": [1, 2]}}

    with pytest.raises(BackendNotAllowedError):
        assert_backend_allowed(env, "non_regional_cloud")
    with pytest.raises(EnvelopeSignatureError):
        verify_envelope(replace(env, allowed_backends=("non_regional_cloud",)), [s1], now=1_700_000_010)
    with pytest.raises(EnvelopeExpiredError):
        verify_envelope(env, [s1], now=1_700_000_100)
    with pytest.raises(TypeError):
        env.payload["prompt"] = "mutated"  # type: ignore[index]
    with pytest.raises(EnvelopeError):
        SignedEnvelope.from_dict({**env.to_dict(), "issued_at": True})
    with pytest.raises(ValueError):
        sign_envelope(
            capability_id="suggest_actions",
            capability_role=CapabilityRole.ASSISTANT,
            authority=Authority.DRAFT,
            required_quality=QualityTier.BASELINE,
            effective_sensitivity=RESTRICTED,
            allowed_backends=("regional_primary",),
            payload={"bad": math.nan},
            secret=s1,
        )


def test_pipeline_narrowed_envelope_signing_and_override_key_restriction():
    spec = _build_reference_spec()
    signed_envelopes: list[SignedEnvelope] = []

    class RecordingExecutor:
        def execute(self, envelope: SignedEnvelope, backend: BackendSpec):
            signed_envelopes.append(envelope)
            return ("regional_primary", {"items": ["Task A"], "summary": "Done"})

    runner = PipelineRunner(spec, RecordingExecutor(), "secret-key-0123456789abcdef")
    ctx = DataContext("u1", "owner", frozenset({"u1"}), frozenset({PERSONAL}))
    consents = [ConsentRecord("u1", "ai_assistant", granted=True, allow_non_regional=True)]

    with pytest.raises(ValueError, match="only update"):
        runner.run(
            spec.pipelines[0],
            {"raw_text": "hello", "member_names": ("Alice",)},
            ctx,
            consents,
            checkpoint_handler=lambda cp, _st: {"member_names": ()} if cp.id == "preview" else None,
        )

    res = runner.run(
        spec.pipelines[0],
        {"raw_text": "hello Alice", "member_names": ("Alice",)},
        ctx,
        consents,
        checkpoint_handler=lambda cp, _st: {} if cp.id == "preview" else None,
        policy_narrower=lambda _cap, _ctx, allowed: allowed & frozenset({"regional_primary"}),
    )
    assert res.status == StepStatus.PAUSED
    assert len(signed_envelopes) == 1
    assert signed_envelopes[0].allowed_backends == ("regional_primary",)
    assert res.trace.backends_used == ("regional_primary",)


def test_guardian_veto_and_full_conformance():
    spec = _build_reference_spec()
    assert_valid_spec(spec)
    report = assert_conforms(
        spec,
        canary_inputs={
            "notes_suggest_actions": (
                {"raw_text": "Ask Alice-Canary-99 to book venue", "member_names": ("Alice-Canary-99",)},
                ("Alice-Canary-99",),
            )
        },
    )
    assert report.passed and report.checks_run >= 14

    called = False

    class BoomExecutor:
        def execute(self, envelope, backend):
            nonlocal called
            called = True
            return {}

    runner = PipelineRunner(spec, BoomExecutor(), "secret-key-0123456789abcdef")
    ctx = DataContext("u1", "owner", frozenset(), frozenset({EXTERNAL}), is_external_only=True)
    res = runner.run(
        spec.pipelines[1],
        {"url": "https://blocked.invalid/test"},
        ctx,
        [ConsentRecord("u1", "ai_guardian", granted=True)],
    )
    assert res.status == StepStatus.VETOED
    assert res.veto and res.veto.code == "blocked_domain"
    assert not called


def test_canary_requires_a_real_capture_and_checks_unicode():
    spec = _build_reference_spec()
    token = "試験-Λ"
    case = ({"raw_text": token, "member_names": (token,)}, (token,))
    inputs = {"notes_suggest_actions": case}
    assert_conforms(spec, canary_inputs=inputs)
    with pytest.raises(AssertionError, match="canary_dispatch"):
        assert_conforms(replace(spec, backends=()), canary_inputs=inputs)
    with pytest.raises(AssertionError, match="canary_pipeline"):
        assert_conforms(spec, canary_inputs={"unknown": case})
    with pytest.raises(AssertionError, match="canary_pii_envelope"):
        assert_conforms(spec, canary_inputs={"notes_suggest_actions": ({"raw_text": token}, (token,))})
    with pytest.raises(AssertionError, match="canary_input"):
        assert_conforms(spec, canary_inputs={"notes_suggest_actions": ({"raw_text": "clean"}, (token,))})


def test_canary_must_reach_later_ai_steps():
    spec = _build_reference_spec()
    pipeline = spec.pipelines[0]
    second = AIStep("review", spec.capabilities[0], lambda s: {"prompt": s["draft"].summary}, "review")
    pipeline = replace(pipeline, steps=(*pipeline.steps[:-1], second, pipeline.steps[-1]))
    spec = replace(spec, pipelines=(pipeline,))
    inputs = {pipeline.id: ({"raw_text": "Alice", "member_names": ("Alice",)}, ("Alice",))}
    with pytest.raises(AssertionError, match="canary_dispatch.*review"):
        assert_conforms(spec, canary_inputs=inputs)

    responses = {(pipeline.id, "draft"): {"items": [], "summary": "clean"}}
    assert_conforms(spec, canary_inputs=inputs, canary_step_outputs=responses)
    responses[pipeline.id, "draft"]["summary"] = "Alice"
    with pytest.raises(AssertionError, match="canary_pii_envelope"):
        assert_conforms(spec, canary_inputs=inputs, canary_step_outputs=responses)


def test_spec_rejects_unsafe_configurations():
    spec = _build_reference_spec()
    bad_roles = {**spec.roles, "managed": RoleSpec("managed", RoleCategory.MANAGED, frozenset({"use_assistant"}))}
    problems = validate_spec(replace(spec, roles=bad_roles))
    assert any("MANAGED role" in p for p in problems)
    with pytest.raises(SpecError):
        assert_valid_spec(replace(spec, roles=bad_roles))

    unsafe_pipe = Pipeline(
        id="unsafe_no_rescrub",
        name="Unsafe",
        steps=(
            DeterministicStep("scrub", lambda s: {"p": "ok"}, "Scrub"),
            HumanCheckpoint("preview", CheckpointKind.PREVIEW_BEFORE_SEND, prompt_key="p"),
            AIStep("draft", spec.capabilities[0], lambda s: {"prompt": s["p"]}, "draft"),
            HumanCheckpoint("approve", CheckpointKind.DRAFT_APPROVAL, prompt_key="draft"),
        ),
    )
    assert any("DeterministicStep" in p for p in validate_spec(replace(spec, pipelines=(unsafe_pipe,))))


def test_guardian_pipeline_requires_post_ai_gate():
    spec = _build_reference_spec()
    bad = Pipeline(
        id="guardian_ai_last",
        name="Guardian ending on AI",
        steps=(
            DeterministicStep("pre", lambda s: {"url": s.get("url", "")}, "Pre-check"),
            AIStep("advise", spec.capabilities[1], lambda s: {"url": s["url"]}, "advisory"),
        ),
    )
    assert any("after its last GUARDIAN AIStep" in p for p in validate_spec(replace(spec, pipelines=(bad,))))
    opt_cp = replace(bad, steps=(*bad.steps, HumanCheckpoint("opt", CheckpointKind.DRAFT_APPROVAL, required=False)))
    assert any("after its last GUARDIAN AIStep" in p for p in validate_spec(replace(spec, pipelines=(opt_cp,))))
    ok_det = replace(bad, steps=(*bad.steps, DeterministicStep("decide", lambda s: {"ok": True}, "Decide")))
    ok_cp = replace(bad, steps=(*bad.steps, HumanCheckpoint("review", CheckpointKind.DRAFT_APPROVAL, prompt_key="advisory")))
    assert not validate_spec(replace(spec, pipelines=(ok_det,)))
    assert not validate_spec(replace(spec, pipelines=(ok_cp,)))
