"""Per-repo configuration v0: `.ido.yml` at the repo root.

Loaded from the GitHub contents API (review path) or straight from disk
(review-local path). Parsed once per review, applied at three points:

  - context build: include/exclude path globs (in addition to builtin skips)
  - gate: severity threshold, categories turned off, inline comment budget
  - multi pipeline: specialists of a turned-off category are not run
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

from ido.llm.schema import FindingCategory, FindingSeverity
from ido.teaching.config import TeachingConfig, parse_teaching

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
    skip_categories: list[str] = field(default_factory=list)  # never posted, agents not run
    incremental: bool | None = None  # None = server setting; False = full review on every push
    rereview_max_per_hour: int | None = None  # may only tighten the server limit
    rereview_max_usd_per_pr: float | None = None  # may only tighten the server limit
    # False: no repository context beyond the diff for this repo (it can only
    # turn the server setting off, never on: the operator pays for it)
    repo_context: bool | None = None
    # chunked review of big PRs (review/chunked.py): False turns it off for this
    # repository (it can only turn the server setting off, never on), and
    # max_review_chunks can only tighten the server limit
    chunked_review: bool | None = None
    max_review_chunks: int | None = None
    # teaching mode for student pull requests (ido.teaching); None = review mode
    teaching: TeachingConfig | None = None
    # proof-carrying findings (ido.proof): this repository opts in to running
    # model-written tests against its PR heads in a sandbox. Default off; the
    # server switch IDO_PROOF_ENABLED must be on as well.
    proof: bool = False
    # .ido.yml could not be read (an error other than 404): teaching mode then
    # falls back to the repository's last known settings (fail closed)
    load_failed: bool = False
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

    def category_allowed(self, category: FindingCategory | str) -> bool:
        value = category.value if isinstance(category, FindingCategory) else str(category)
        return value not in self.skip_categories

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "include": self.include,
            "exclude": self.exclude,
            "severity_threshold": self.severity_threshold,
            "max_inline_comments": self.max_inline_comments,
            "skip_categories": self.skip_categories,
            "incremental": self.incremental,
            "rereview_max_per_hour": self.rereview_max_per_hour,
            "rereview_max_usd_per_pr": self.rereview_max_usd_per_pr,
            "repo_context": self.repo_context,
            "chunked_review": self.chunked_review,
            "max_review_chunks": self.max_review_chunks,
            "proof": self.proof,
            "mode": "teaching" if self.teaching is not None else "review",
            **({"teaching": self.teaching.to_dict()} if self.teaching is not None else {}),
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

    skip = data.get("skip_categories")
    allowed = [c.value for c in FindingCategory]
    if skip is None:
        pass
    elif isinstance(skip, list) and all(isinstance(v, str) for v in skip):
        unknown = [v for v in skip if v not in allowed]
        if unknown:
            cfg.issues.append(f"skip_categories: unknown {unknown}; allowed {allowed}")
        cfg.skip_categories = [v for v in allowed if v in skip]  # known ones still apply
    else:
        cfg.issues.append(f"skip_categories must be a list of categories from {allowed}")

    incremental = data.get("incremental")
    if incremental is None:
        pass
    elif isinstance(incremental, bool):
        cfg.incremental = incremental
    else:
        cfg.issues.append("incremental must be a boolean")

    per_hour = data.get("rereview_max_per_hour")
    if per_hour is None:
        pass
    elif isinstance(per_hour, int) and not isinstance(per_hour, bool) and 1 <= per_hour <= 60:
        cfg.rereview_max_per_hour = per_hour
    else:
        cfg.issues.append("rereview_max_per_hour must be an int in 1..60")

    per_pr = data.get("rereview_max_usd_per_pr")
    if per_pr is None:
        pass
    elif (
        isinstance(per_pr, int | float)
        and not isinstance(per_pr, bool)
        and 0 < float(per_pr) <= 1000
    ):
        cfg.rereview_max_usd_per_pr = float(per_pr)
    else:
        cfg.issues.append("rereview_max_usd_per_pr must be a number in (0, 1000]")

    repo_context = data.get("repo_context")
    if repo_context is None:
        pass
    elif isinstance(repo_context, bool):
        cfg.repo_context = repo_context
    else:
        cfg.issues.append("repo_context must be a boolean")

    chunked = data.get("chunked_review")
    if chunked is None:
        pass
    elif isinstance(chunked, bool):
        cfg.chunked_review = chunked
    else:
        cfg.issues.append("chunked_review must be a boolean")

    chunks = data.get("max_review_chunks")
    if chunks is None:
        pass
    elif isinstance(chunks, int) and not isinstance(chunks, bool) and 1 <= chunks <= 50:
        cfg.max_review_chunks = chunks
    else:
        cfg.issues.append("max_review_chunks must be an int in 1..50")

    proof = data.get("proof")
    if proof is None:
        pass
    elif isinstance(proof, bool):
        cfg.proof = proof
    else:
        cfg.issues.append("proof must be a boolean")

    cfg.teaching = parse_teaching(data, cfg.issues)

    for issue in cfg.issues:
        logger.warning(".ido.yml issue: %s", issue)
    return cfg


def load_repo_config_local(repo_path: str) -> RepoConfig:
    path = Path(repo_path) / ".ido.yml"
    if not path.is_file():
        return RepoConfig()
    return parse_repo_config(path.read_text(encoding="utf-8"))


def load_repo_config_github(github, repo_full_name: str, ref: str = "") -> RepoConfig:
    """Fetch `.ido.yml` via the contents API. 404 → defaults (most repos); any
    other error → defaults with `load_failed` set (teaching mode keeps its last
    known settings then, see ido.teaching.config.resolve_teaching)."""
    try:
        raw = github.get_file_contents(repo_full_name, ".ido.yml", ref=ref)
    except Exception as exc:  # noqa: BLE001 - missing file or transient error → defaults
        cfg = RepoConfig()
        if getattr(exc, "status", None) != 404:
            cfg.load_failed = True
        return cfg
    return parse_repo_config(raw)
