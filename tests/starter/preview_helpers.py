"""Client-side projection of a successful preview into explicit approval."""

from uuid import uuid4


def approve(preview):
    assert preview["preview_ref"] and not preview["prompt_warning"]
    return {
        "preview_ref": preview["preview_ref"],
        "approve_send": True,
        "revision": preview["revision"],
        "preferred_backend_id": preview["preferred_backend_id"],
        "prompt_text": preview["preview_text"],
    }


def unissued(revision=1):
    return {
        "preview_ref": str(uuid4()), "approve_send": True, "revision": revision,
        "preferred_backend_id": "regional_strict_default", "prompt_text": "Unreviewed",
    }
