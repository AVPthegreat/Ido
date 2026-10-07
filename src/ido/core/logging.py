"""Logging setup: stdlib only, text or JSON output, configured once per process."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

from ido.core.config import get_settings

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    """One JSON object per line — the format to use in prod."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def setup_logging() -> None:
    """Idempotent: safe to call from API, worker, and CLI alike."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    settings = get_settings()
    handler = logging.StreamHandler(sys.stdout)
    if settings.log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))

    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level.upper())

    # uvicorn's access log duplicates our request middleware log
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    _CONFIGURED = True
