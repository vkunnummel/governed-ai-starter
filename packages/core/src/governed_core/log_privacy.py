"""Strip query strings from uvicorn access logs so sensitive params never hit log sinks."""

from __future__ import annotations

import logging


class HideQueryStrings(logging.Filter):
    """Replace ``/path?secret=1`` with ``/path`` in uvicorn.access log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) >= 3:
            path = record.args[2]
            if isinstance(path, str) and "?" in path:
                args = list(record.args)
                args[2] = path.split("?", 1)[0]
                record.args = tuple(args)
        return True
