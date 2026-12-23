"""Style B executable AI pipeline for starter notes: Suggest Action Items (DRAFT only)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Annotated, Any

from governed_metamodel import (
    AICapability,
    AIStep,
    Authority,
    CapabilityRole,
    CheckpointKind,
    DeterministicStep,
    FieldRef,
    HumanCheckpoint,
    Pipeline,
    QualityTier,
    StrictModel,
    Veto,
)
from pydantic import Field, StringConstraints

ActionItem = Annotated[str, StringConstraints(min_length=1, max_length=200)]

# The structured inference adapter accepts 12,000 code points. Leave room in
# its 64 KiB request for the schema, instructions and signed envelope.
MAX_PROMPT_CHARS = 12_000
MAX_PROMPT_BYTES = 48_000


class ActionItemsDraft(StrictModel):
    """Strict output contract for AI-proposed action items (extra fields forbidden)."""

    action_items: tuple[ActionItem, ...] = Field(min_length=1, max_length=6)
    summary: str = Field(default="", max_length=300)


SUGGEST_ACTIONS_CAPABILITY = AICapability(
    id="suggest_action_items",
    role=CapabilityRole.ASSISTANT,
    authority=Authority.DRAFT,
    permission="use_assistant",
    output_schema=ActionItemsDraft,
    inputs=(FieldRef("notes", "title"), FieldRef("notes", "body")),
    required_quality=QualityTier.BASELINE,
    required_consent_scope="ai_assistant",
)


def _compile_scrubber(names: tuple[str, ...]) -> re.Pattern[str] | None:
    tokens: set[str] = set()
    for raw in names:
        clean = unicodedata.normalize("NFC", str(raw or "")).strip()
        if not clean:
            continue
        tokens.add(clean)
        for part in re.split(r"\s+", clean):
            if len(part) >= 3:
                tokens.add(part)
    if not tokens:
        return None
    ordered = sorted(tokens, key=lambda token: (-len(token), token))
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in ordered) + r")(?!\w)", re.IGNORECASE)


def _scrub(text: str, member_names: tuple[str, ...], group_name: str) -> str:
    # Preserve existing markers even when a member is named "Member".
    cleaned = unicodedata.normalize("NFC", text)
    for names, marker in ((member_names, "[MEMBER]"), ((group_name,), "[WORKSPACE]")):
        pattern = _compile_scrubber(names)
        if pattern:
            parts = re.split(r"(\[MEMBER\]|\[WORKSPACE\])", cleaned)
            parts[::2] = [pattern.sub(marker, chunk) for chunk in parts[::2]]
            cleaned = "".join(parts)
    return cleaned


def scrub_member_names(state: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministic Step 1: redact member and workspace names before preview."""
    names = tuple(state.get("member_names") or ())
    group_name = str(state.get("group_name") or "")
    title = _scrub(str(state.get("title") or ""), names, group_name)
    body = _scrub(str(state.get("body") or ""), names, group_name)
    lines = [f"Title: {title}"]
    if body:
        lines.append(f"Body:\n{body}")
    return {"scrubbed_prompt": "\n\n".join(lines)}


def scrub_override_prompt(state: Mapping[str, Any]) -> dict[str, Any] | Veto:
    """Deterministic Step 3: re-scrub human-edited prompt so known names cannot be re-introduced."""
    names = tuple(state.get("member_names") or ())
    group_name = str(state.get("group_name") or "")
    prompt = str(state.get("scrubbed_prompt") or "")
    cleaned = _scrub(prompt, names, group_name).replace("\r\n", "\n").replace("\r", "\n").strip()
    if re.search(r"</?untrusted_input\s*>", cleaned, re.IGNORECASE):
        return Veto(code="reserved_tag", reason="Remove the reserved untrusted_input tag before sending.")
    if not cleaned.strip():
        return Veto(code="empty_prompt", reason="Enter text before generating a draft.")
    # Match the UTF-8 JSON sent by the HTTP client, including escaped controls
    # but excluding the two surrounding quotation marks.
    size = len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8")) - 2
    if len(cleaned) > MAX_PROMPT_CHARS or size > MAX_PROMPT_BYTES:
        return Veto(
            code="prompt_too_large",
            reason=(
                f"Shorten the prompt. After redaction it uses {len(cleaned):,} of {MAX_PROMPT_CHARS:,} "
                f"characters and {size:,} of {MAX_PROMPT_BYTES:,} bytes."
            ),
        )
    return {"scrubbed_prompt": cleaned}


def _build_ai_input(state: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "task_kind": "structured_llm",
        "instruction": (
            "Suggest 3 to 5 concise, concrete next action items for this workspace note, "
            "plus an optional one-sentence summary. Match the language of the input."
        ),
        "user_input": str(state["scrubbed_prompt"]),
        "output_schema": ActionItemsDraft.model_json_schema(),
    }


SUGGEST_ACTIONS_PIPELINE = Pipeline(
    id="starter_suggest_actions",
    name="Suggest action items for a note",
    steps=(
        DeterministicStep("scrub_member_names", scrub_member_names, "Redact member and workspace names"),
        HumanCheckpoint("preview", CheckpointKind.PREVIEW_BEFORE_SEND, prompt_key="scrubbed_prompt"),
        DeterministicStep("scrub_override_prompt", scrub_override_prompt, "Re-scrub edited preview prompt"),
        AIStep(
            id="generate_actions",
            capability=SUGGEST_ACTIONS_CAPABILITY,
            input_builder=_build_ai_input,
            input_keys=("scrubbed_prompt",),
            output_key="draft",
        ),
        HumanCheckpoint("approve_draft", CheckpointKind.DRAFT_APPROVAL, prompt_key="draft"),
    ),
)
