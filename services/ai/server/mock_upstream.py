"""Local-development mock OpenAI-compatible upstream (for ``--profile dev-ai`` only).

Lets developers run the full governed pipeline (Preview -> HMAC SignedEnvelope ->
ai runtime -> mock upstream -> HTML/URL sanitizer -> StrictModel draft -> human
approval) with zero external API keys.
"""

from __future__ import annotations

import json
import os
import re

import uvicorn
from fastapi import FastAPI, Request

app = FastAPI(title="dev-mock-llm", docs_url=None, redoc_url=None, openapi_url=None)
app.state.calls = 0

_TITLE_RE = re.compile(r"Title:\s*(.+)")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/demo/count")
async def request_count() -> dict[str, int]:
    """The single-process development mock keeps only an aggregate count."""
    return {"calls": app.state.calls}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> dict:
    app.state.calls += 1
    body = await request.json()
    messages = body.get("messages") or []
    user_text = ""
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user":
            user_text = str(msg.get("content") or "")
            break

    match = _TITLE_RE.search(user_text)
    subject = match.group(1).strip()[:80] if match else "this workspace note"
    draft = {
        "action_items": [
            f"Clarify the scope and success criteria for: {subject}",
            "List any open questions or dependencies to confirm with collaborators",
            "Break the first deliverable into a 30-minute starter task",
        ],
        "summary": f"Draft action plan derived strictly from the scrubbed input for {subject}.",
    }
    return {
        "id": "mock-cmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": json.dumps(draft)},
                "finish_reason": "stop",
            }
        ],
    }


if __name__ == "__main__":
    port = int(os.environ.get("MOCK_LLM_PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port, server_header=False, proxy_headers=False)  # nosec B104
