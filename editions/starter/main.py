"""Composition root for the starter edition (run with: uvicorn starter.main:app)."""

from __future__ import annotations

import os

os.umask(0o077)

from governed_core import app as app_builder  # noqa: E402
from governed_core.settings import Settings  # noqa: E402
from governed_metamodel import load_secret_files  # noqa: E402

load_secret_files()

from starter.edition import EDITION as STARTER  # noqa: E402

EDITIONS = {STARTER.name: STARTER}


def create_app(settings: Settings | None = None, *, skip_db_startup_check: bool = False):
    active = settings or Settings.from_env()
    if active.edition not in EDITIONS:
        raise ValueError(f"Unknown EDITION {active.edition!r}; known: {', '.join(EDITIONS)}")
    return app_builder.create_app(
        active,
        EDITIONS[active.edition],
        skip_db_startup_check=skip_db_startup_check,
    )


app = create_app() if os.environ.get("EDITION") else None
