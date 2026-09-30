# Configures structured JSON logging using structlog. It formats log events with metadata fields (request_id, run_id, stage, duration_ms) and includes a Redaction Processor that automatically detects and replaces API tokens and secrets with [REDACTED] before writing to logs.z

"""
ido.core.logging — Structured JSON logging with automatic secret redaction.
"""
import re
import logging
from typing import Any, Dict
import structlog

# Regex patterns for secret tokens to redact from logs
SECRET_PATTERNS = [
    re.compile(r"sk-[a-zA-Z0-9]{32,}"),             # Generic secret keys
    re.compile(r"sk-ant-[a-zA-Z0-9_\-]{32,}"),      # Anthropic API keys
    re.compile(r"ghp_[a-zA-Z0-9]{36}"),             # GitHub Personal Access Tokens
    re.compile(r"gho_[a-zA-Z0-9]{36}"),             # GitHub OAuth Tokens
    re.compile(r"(?:bearer|token|password|secret)=[\"']?([^\"'\s]+)", re.IGNORECASE),
]


def redact_secrets_processor(logger: Any, method_name: str, event_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Scans log event dictionaries and redacts sensitive strings with [REDACTED].
    """
    for key, value in event_dict.items():
        if isinstance(value, str):
            for pattern in SECRET_PATTERNS:
                event_dict[key] = pattern.sub("[REDACTED]", event_dict[key])
    return event_dict


def setup_logging(log_level: str = "INFO") -> None:
    """
    Configures structlog to output JSON-formatted logs with secret redaction.
    """
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            redact_secrets_processor,
            structlog.processors.JSONRenderer()
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(log_level)),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


# Expose pre-configured logger
logger = structlog.get_logger()
