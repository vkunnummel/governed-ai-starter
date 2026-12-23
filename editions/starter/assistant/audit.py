"""Content-free events for the starter's preview, dispatch, draft and save decisions."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from governed_core import crypto, roles, web
from governed_core.ai import consents
from governed_core.groups import db as groups

from starter.assistant.pipelines import SUGGEST_ACTIONS_CAPABILITY

# Never copy exception messages, user-supplied backend IDs or arbitrary provider codes to the log.
_REASONS = frozenset({
    "ai_consent_required", "ai_not_allowed", "subject_consent_missing", "approval_required",
    "assistant_off", "assistant_unavailable", "consent_review_required", "destination_changed",
    "empty_prompt", "invalid_ai_output", "not_allowed", "not_found", "note_conflict",
    "preview_required", "prompt_too_large", "reserved_tag", "too_many_requests", "upstream_error",
})


def preview_event_id(ref: UUID) -> UUID:
    """Link a consumed preview without retaining the usable reference."""
    return UUID(hex=crypto.lookup_hash(f"starter-review-event:{ref}")[:32])


def draft_binding(gid: UUID, actor_id: UUID, note_id: UUID, request_id: str) -> str:
    return crypto.lookup_hash(f"starter-save:{gid}:{actor_id}:{note_id}:{request_id}")


@dataclass
class Attempt:
    group_id: UUID
    actor_id: UUID
    request_id: str = field(default_factory=lambda: uuid4().hex)
    basis_ids: list[UUID] = field(default_factory=list)
    backend_id: str | None = None
    dispatched: bool = False

    def record(
        self, event: str, *, conn: Any = None, reason: str | None = None,
        event_id: UUID | None = None, binding_hash: str | None = None,
    ) -> None:
        groups.log_event(
            self.group_id, self.actor_id, event, conn=conn, event_id=event_id, request_id=self.request_id,
            policy_version=consents.POLICY_VERSION, scope=SUGGEST_ACTIONS_CAPABILITY.id,
            reason=reason, backend_id=self.backend_id, basis_ids=self.basis_ids or None, binding_hash=binding_hash,
        )


@contextmanager
def attempt(me: dict, stage: str) -> Iterator[Attempt]:
    """Record denials only after the authorization transaction has rolled back."""
    decision = Attempt(me["group_id"], me["id"])
    try:
        if not roles.can(me, "use_assistant"):
            raise web.ApiError(403, "not_allowed", "AI access is unavailable.")
        yield decision
    except Exception as exc:
        reason = "internal_error"
        if isinstance(exc, web.ApiError):
            code = exc.audit_reason or exc.code
            reason = code if code in _REASONS else "request_rejected"
        event = "ai_execution_failed" if decision.dispatched else f"ai_{stage}_denied"
        decision.record(event, reason=reason)
        raise


def record_save(conn: Any, gid: UUID, actor_id: UUID, note_id: UUID, request_id: str) -> None:
    """Called under the note write lock, in the same transaction as the conditional update."""
    generated = conn.execute(
        """SELECT policy_version, scope, backend_id FROM activity_log AS draft
           WHERE group_id = %s AND actor_id = %s AND request_id = %s
             AND event = 'ai_draft_generated' AND binding_hash = %s
             AND NOT EXISTS (
                 SELECT 1 FROM activity_log AS saved WHERE saved.group_id = draft.group_id
                 AND saved.request_id = draft.request_id AND saved.event = 'ai_draft_saved'
             )""",
        (gid, actor_id, request_id, draft_binding(gid, actor_id, note_id, request_id)),
    ).fetchone()
    if not generated:
        raise web.ApiError(409, "invalid_draft", "This draft is unavailable or has already been saved.")
    groups.log_event(gid, actor_id, "ai_draft_saved", conn=conn, request_id=request_id, **generated)
