"""Anti-bloat guard, optional clean-room wordlist check, and 500-line per-file size budget."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
THIS_FILE = Path(__file__).resolve()

# Removed legacy client-handoff and ghost schema symbols must never return.
# Pass additional comma-separated terms via CLEAN_ROOM_EXTRA_TERMS for private pre-publish scans.
FORBIDDEN_TERMS: tuple[str, ...] = (
    "handoff_" + "pasteback",
    "allow_" + "handoff",
    "user_" + "client",
    "invite_" + "codes",
    "login_" + "attempts",
    "account_" + "groups",
)

TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".yml",
    ".yaml",
    ".toml",
    ".txt",
    ".sh",
    ".sql",
    ".js",
    ".css",
    ".html",
    ".ini",
    ".template",
    ".example",
}
CODE_SUFFIXES = {".py", ".js", ".css", ".html"}
SKIP_DIRS = {".git", ".pytest_cache", ".ruff_cache", "__pycache__", ".venv", "venv"}
MAX_LINES = 500


def _active_forbidden_terms() -> tuple[str, ...]:
    extra = [
        item.strip().lower()
        for item in os.environ.get("CLEAN_ROOM_EXTRA_TERMS", "").split(",")
        if item.strip()
    ]
    return (*FORBIDDEN_TERMS, *extra)


def _iter_repo_files():
    for path in REPO_ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


def test_clean_room_zero_removed_bloat():
    terms = _active_forbidden_terms()
    violations: list[str] = []
    for path in _iter_repo_files():
        if path.resolve() == THIS_FILE:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in (
            "Dockerfile",
            "Caddyfile",
            "LICENSE",
            "NOTICE",
            ".dockerignore",
        ):
            continue
        content = path.read_text(encoding="utf-8", errors="ignore").lower()
        rel = path.relative_to(REPO_ROOT)
        for term in terms:
            if term in content:
                violations.append(f"{rel}: contains forbidden term {term!r}")
    assert not violations, "Clean-room or bloat leakage detected:\n- " + "\n- ".join(violations)


def test_source_file_size_budget():
    oversized: list[str] = []
    for path in _iter_repo_files():
        if path.suffix.lower() not in CODE_SUFFIXES:
            continue
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > MAX_LINES:
            oversized.append(f"{path.relative_to(REPO_ROOT)}: {lines} lines (limit {MAX_LINES})")
    assert not oversized, "Files exceed 500-line size budget:\n- " + "\n- ".join(oversized)
