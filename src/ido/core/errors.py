"""Shared error types. Small on purpose — phases extend, never replace."""

from __future__ import annotations


class IdoError(Exception):
    """Base class for expected Ido errors (safe to show in logs/responses)."""

    code = "ido_error"


class ConfigurationError(IdoError):
    code = "configuration_error"
