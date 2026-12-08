"""Hardened entrypoint for the stateless AI runtime."""

from __future__ import annotations

import contextlib
import logging
import os
import resource
import sys

import uvicorn
from governed_metamodel import SecretFileError, load_secret_files

from server.main import create_app
from server.settings import Settings, SettingsError


def harden_process() -> None:
    os.umask(0o077)
    with contextlib.suppress(OSError, ValueError):
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main() -> None:
    harden_process()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        load_secret_files()
        settings = Settings.from_env()
    except (SecretFileError, SettingsError) as exc:
        print(f"governed-ai startup refused: {exc}", file=sys.stderr)
        sys.exit(2)

    app = create_app(settings)
    # Reserve +16 connection headroom above execution semaphore so /health/ready probes never starve.
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        server_header=False,
        proxy_headers=False,
        limit_concurrency=settings.max_connections + 16,
        timeout_keep_alive=15,
    )


if __name__ == "__main__":
    main()
