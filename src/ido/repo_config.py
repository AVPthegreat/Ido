"""Per-repo configuration v0: `.ido.yml` at the repo root.

Loaded from the GitHub contents API (review path) or straight from disk
(review-local path). Parsed once per review, applied at three points:

  - context build: include/exclude path globs (in addition to builtin skips)
  - gate: severity threshold + inline comment budget overrides
  - ingest: kill switch (`enabled: false` skips the repo entirely)

Validation is strict-but-forgiving: unknown keys are ignored, invalid values
fall back to defaults with a warning collected in `issues` (audited, never
fatal — a bad config file must not break reviews).
"""

from __future__ import annotations

import fnmatch
import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ido.llm.schema import FindingSeverity

logger = logging.getLogger("ido.repo_config")

SEVERITY_FLOOR = {
    FindingSeverity.critical: 0,
    FindingSeverity.high: 1,
    FindingSeverity.medium: 2,
    FindingSeverity.low: 3,
}


@dataclass
class RepoConfig:
    enabled: bool = True
    include: list[str] = field(default_factory=list)  # empty = everything
    exclude: list[str] = field(default_factory=list)
    severity_threshold: str = "low"  # post only this severity and above
    max_inline_comments: int | None = None  # None = global default
    issues: list[str] = field(default_factory=list)  # config problems, audited

    def path_allowed(self, path: str) -> bool:
        if self.include and not any(fnmatch.fnmatch(path, p) for p in self.include):
            return False
        return not any(fnmatch.fnmatch(path, p) for p in self.exclude)

    def severity_allowed(self, severity: FindingSeverity) -> bool:
        try:
            return (
                SEVERITY_FLOOR[severity] <= SEVERITY_FLOOR[FindingSeverity(self.severity_threshold)]
            )
        except ValueError:
            return True  # invalid threshold already recorded in issues

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "include": self.include,
            "exclude": self.exclude,
            "severity_threshold": self.severity_threshold,
            "max_inline_comments": self.max_inline_comments,
        }


def parse_repo_config(raw: str | None) -> RepoConfig:
    """Parse `.ido.yml` content. Missing/blank file → all defaults."""
    cfg = RepoConfig()
    if not raw or not raw.strip():
        return cfg
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        cfg.issues.append(f"yaml parse error: {exc}")
        return cfg
    if not isinstance(data, dict):
        cfg.issues.append("top level must be a mapping")
        return cfg

    if isinstance(data.get("enabled"), bool):
        cfg.enabled = data["enabled"]
    elif "enabled" in data:
        cfg.issues.append("enabled must be a boolean")

    for key in ("include", "exclude"):
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            setattr(cfg, key, value)
        else:
            cfg.issues.append(f"{key} must be a list of path globs")

    threshold = data.get("severity_threshold")
    if threshold is None:
        pass
    elif threshold in SEVERITY_FLOOR:
        cfg.severity_threshold = threshold
    else:
        cfg.issues.append(f"severity_threshold must be one of {list(SEVERITY_FLOOR)}")

    budget = data.get("max_inline_comments")
    if budget is None:
        pass
    elif isinstance(budget, int) and 0 <= budget <= 20:
        cfg.max_inline_comments = budget
    else:
        cfg.issues.append("max_inline_comments must be an int in 0..20")

    for issue in cfg.issues:
        logger.warning(".ido.yml issue: %s", issue)
    return cfg


def load_repo_config_local(repo_path: str) -> RepoConfig:
    path = Path(repo_path) / ".ido.yml"
    if not path.is_file():
        return RepoConfig()
    return parse_repo_config(path.read_text(encoding="utf-8"))


def load_repo_config_github(github, repo_full_name: str, ref: str = "") -> RepoConfig:
    """Fetch `.ido.yml` via the contents API. 404 → defaults (most repos)."""
    try:
        raw = github.get_file_contents(repo_full_name, ".ido.yml", ref=ref)
    except Exception:  # noqa: BLE001 - missing file or transient error → defaults
        return RepoConfig()
    return parse_repo_config(raw)
