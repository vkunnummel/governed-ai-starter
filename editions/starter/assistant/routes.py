"""Review the exact action-item input before authorizing one model request."""

from __future__ import annotations

from contextlib import ExitStack
from uuid import UUID

from fastapi import APIRouter
from governed_core import ai as core_ai
from governed_core import db, deps, roles, schemas, web
from governed_metamodel import BackendSpec, SignedEnvelope, Veto
from pydantic import ConfigDict, Field, StrictBool

from starter.assistant import approvals, audit
from starter.assistant.pipelines import (
    MAX_PROMPT_BYTES,
    MAX_PROMPT_CHARS,
    SUGGEST_ACTIONS_PIPELINE,
    _build_ai_input,
    scrub_override_prompt,
)

router = APIRouter()


class PreviewActionsIn(schemas.Strict):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    prompt_text: str | None = Field(default=None, min_length=1, max_length=MAX_PROMPT_CHARS)
    revision: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)
    preferred_backend_id: str | None = Field(default=None, min_length=1, max_length=64)


class ExecuteActionsIn(schemas.Strict):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    preview_ref: UUID
    approve_send: StrictBool
    revision: int = Field(strict=True, ge=1, le=2**63 - 1)
    prompt_text: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)
    preferred_backend_id: str = Field(min_length=1, max_length=64)


def _require_revision(revision: int | None, binding: dict) -> None:
    if revision != binding["revision"]:
        raise web.ApiError(409, "note_conflict", "This note changed. Preview the latest version before sending.")


@router.post("/notes/{note_id}/assistant/actions/preview")
def preview_actions(
    note_id: UUID, me: deps.Me, body: PreviewActionsIn | None = None,
) -> dict:
    body = body or PreviewActionsIn()
    if not roles.can(me, "use_assistant"):
        raise web.ApiError(403, "not_allowed", "AI access is unavailable.")
    core_ai.check_member_attempt(me, "preview")
    with audit.attempt(me, "preview") as decision, ExitStack() as transaction:
        c = transaction.enter_context(db.connect(me["group_id"]))
        state, binding = approvals.locked_state(c, me, note_id, decision.basis_ids)
        if body.prompt_text is not None or body.revision is not None:
            _require_revision(body.revision, binding)
        outcome = core_ai.run_preview(
            SUGGEST_ACTIONS_PIPELINE, state, me, entities=(core_ai.EntityRef("notes", note_id),),
            conn=c, member_rate_checked=True,
        )
        routes = outcome.destinations
        selected = next((b for b in routes if b.id == body.preferred_backend_id), None)
        if body.preferred_backend_id is not None and selected is None:
            raise web.ApiError(409, "destination_changed", "That destination is unavailable. Refresh the preview.")
        selected = selected or routes[0]
        decision.backend_id = selected.id
        text = body.prompt_text if body.prompt_text is not None else outcome.preview_text
        checked = scrub_override_prompt({**state, "scrubbed_prompt": text})
        # Oversized previews remain editable but cannot authorize any dispatch.
        receipt = {"preview_ref": None, "expires_at": None}
        warning = None
        if isinstance(checked, Veto):
            warning = checked.reason
            decision.record("ai_preview_denied", conn=c, reason=checked.code)
        else:
            text = checked["scrubbed_prompt"]
            receipt = approvals.issue(c, binding, _build_ai_input(checked), outcome.effective_sensitivity, selected)
            decision.record(
                "ai_preview_allowed", conn=c, reason="policy_allowed",
                event_id=audit.preview_event_id(receipt["preview_ref"]),
            )
    return {
        **receipt,
        "revision": binding["revision"],
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "max_prompt_bytes": MAX_PROMPT_BYTES,
        "prompt_warning": warning,
        "preview_text": text,
        "preferred_backend_id": selected.id,
        "allowed_backends": list(outcome.allowed_backends),
        "destinations": [{"id": b.id, "label": b.label or b.id, "quality": b.quality_tier.value} for b in routes],
        "routing_warning": outcome.routing_warning,
        "effective_sensitivity": outcome.effective_sensitivity,
        "configured": outcome.configured,
    }


@router.post("/notes/{note_id}/assistant/actions/execute")
def execute_actions(
    note_id: UUID, body: ExecuteActionsIn, me: deps.Me,
) -> dict:
    if not roles.can(me, "use_assistant"):
        raise web.ApiError(403, "not_allowed", "AI access is unavailable.")
    core_ai.check_member_attempt(me, "execute")
    with audit.attempt(me, "execute") as decision, ExitStack() as transaction:
        if not body.approve_send:
            raise web.ApiError(422, "approval_required", "Approve sending the reviewed text first.")
        c = transaction.enter_context(db.connect(me["group_id"]))
        state, binding = approvals.locked_state(c, me, note_id, decision.basis_ids)
        _require_revision(body.revision, binding)

        def authorize(envelope: SignedEnvelope, backend: BackendSpec) -> None:
            # Compare the exact final payload after the second redaction pass.
            payload = envelope.unfrozen_payload()
            if payload["user_input"] != body.prompt_text or envelope.capability_id != binding["capability"]:
                raise web.ApiError(409, "preview_required", "Review the updated text before sending.")
            key = approvals.digest(body.preview_ref, binding, payload, envelope.effective_sensitivity, backend)
            approvals.consume(c, me["group_id"], key)
            decision.request_id = envelope.request_id
            decision.backend_id = backend.id
            decision.basis_ids.append(audit.preview_event_id(body.preview_ref))
            decision.record("ai_send_allowed", conn=c, reason="review_and_policy_valid")
            # Commit before network I/O. A timeout must never make this reference reusable.
            transaction.close()
            decision.dispatched = True

        outcome = core_ai.run_execute(
            SUGGEST_ACTIONS_PIPELINE, state, me, entities=(core_ai.EntityRef("notes", note_id),),
            prompt_override=body.prompt_text, preferred_backend_id=body.preferred_backend_id,
            conn=c, before_dispatch=authorize, member_rate_checked=True,
        )
        decision.record(
            "ai_draft_generated",
            binding_hash=audit.draft_binding(me["group_id"], me["id"], note_id, decision.request_id),
        )
    return {
        "request_id": decision.request_id,
        "backend_id": outcome.backend_id,
        "effective_sensitivity": outcome.effective_sensitivity,
        "draft": outcome.draft.model_dump() if outcome.draft else {},
    }
