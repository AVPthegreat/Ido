"""Per-repository settings for production fixes: the `prodfix:` block of `.ido.yml`.

    prodfix:
      auto_merge: true                     # opt in (default false)
      test_command: "python -m pytest -q"  # the repo's existing tests (optional)
      required_checks: ["ci / test"]       # CI checks that must be green
      required_check_apps: [github-actions] # who may produce them (slug / app id);
                                           # default IDO_PRODFIX_REQUIRED_CHECK_APPS
      risky_paths: ["src/ledger/*"]        # extra never-auto-merge globs (adds only)

Read from the default branch head, never from a fix branch, so a fix can
not opt itself in. Invalid values fall back to the safe default (off) and are
recorded in `issues`.
"""

from __future__ import annotations

import fnmatch
import shlex
from dataclasses import dataclass, field

import yaml

# the rq job_timeout of run_prodfix (ido.queue.enqueue): the whole job's time
# budget; the regression test's vetting gets what is left of it after the
# sandbox runs are reserved (ido.prodfix.worker.vet_deadline)
PRODFIX_JOB_TIMEOUT_SECONDS = 900
# kept back for slack (commit, PR, audit) after the vetting and the runs
PRODFIX_JOB_SLACK_SECONDS = 60
# sandbox runs per job at most: before the fix, after it, the repo's tests
PRODFIX_MAX_RUNS = 3


def sandbox_timeout_problem(timeout_s: float) -> str | None:
    """Why IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS cannot work, or None.

    Every sandbox run may take the whole timeout, and the job must still have
    time left for the vetting before them: PRODFIX_MAX_RUNS * timeout plus
    the slack must stay under the job's budget, else the vetting deadline
    lands before the job even starts (every proof silently PR only)."""
    if timeout_s <= 0:
        return "IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS must be positive"
    reserve = PRODFIX_MAX_RUNS * timeout_s + PRODFIX_JOB_SLACK_SECONDS
    if reserve >= PRODFIX_JOB_TIMEOUT_SECONDS:
        limit = (PRODFIX_JOB_TIMEOUT_SECONDS - PRODFIX_JOB_SLACK_SECONDS) / PRODFIX_MAX_RUNS
        return (
            f"IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS={timeout_s:g} leaves no time in the "
            f"{PRODFIX_JOB_TIMEOUT_SECONDS}s prodfix job ({PRODFIX_MAX_RUNS} sandbox runs + "
            f"{PRODFIX_JOB_SLACK_SECONDS}s slack): it must be below {limit:g}"
        )
    return None


# Paths a fix may touch only with a human merge. Lower-cased globs matched
# against the lower-cased path (a substring glob like *auth* also matches
# "oauth" and "author": deliberately over-broad, false blocks only cost a
# human click).
RISKY_GLOBS: tuple[str, ...] = (
    # schema and data migrations
    "*migrations/*",
    "*migrate*",
    "alembic/*",
    "*.sql",
    # authentication and authorization
    "*auth*",
    "*login*",
    "*session*",
    "*permission*",
    "*password*",
    "*security*",
    "*token*",
    "*crypto*",
    # payments and money
    "*payment*",
    "*billing*",
    "*checkout*",
    "*invoice*",
    "*stripe*",
    "*razorpay*",
    "*refund*",
    "*wallet*",
    # configuration, deploy and dependencies
    "*.yml",
    "*.yaml",
    "*.toml",
    "*.ini",
    "*.cfg",
    "*.env*",
    "*.json",
    "*dockerfile*",
    "*settings*.py",
    "settings/*",
    "*/settings/*",
    "*config*",
    # configuration MODULES: URL routing, app entry points, middleware, CORS,
    # environment, feature flags and constants change behaviour app-wide
    # (any extension, at the root or in any directory)
    *(
        glob
        for stem in (
            "conf",
            "urls",
            "routes",
            "constants",
            "const",
            "consts",
            "wsgi",
            "asgi",
            "middleware",
            "middlewares",
            "cors",
            "env",
            "environment",
            "flags",
            "feature_flags",
            "features",
        )
        for glob in (f"{stem}.*", f"*/{stem}.*")
    ),
    "*middleware*",
    "*cors*",
    "*feature_flag*",
    ".github/*",
    "*requirements*.txt",
    "*.lock",
    "conftest.py",
    "*/conftest.py",
    "setup.py",
    "makefile",
    # package initialisers run on every import of the package; server and
    # worker config modules run at process start
    "__init__.py",
    "*/__init__.py",
    "*.conf.py",
    "gunicorn*.py",
    "*/gunicorn*.py",
    "celery*.py",
    "*/celery*.py",
)


@dataclass
class ProdfixRepoConfig:
    auto_merge: bool = False
    test_command: list[str] = field(default_factory=list)  # argv, never a shell string
    required_checks: list[str] = field(default_factory=list)
    required_check_apps: list[str] = field(default_factory=list)  # empty = server default
    risky_paths: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    def risky(self, path: str) -> str | None:
        """The glob that marks `path` risky, or None."""
        low = path.lower()
        for glob in (*RISKY_GLOBS, *[p.lower() for p in self.risky_paths]):
            if fnmatch.fnmatch(low, glob):
                return glob
        return None

    def check_apps(self, default: str) -> frozenset[str]:
        """Expected producers of required checks: the repo's list, else the server's."""
        raw = self.required_check_apps or default.split(",")
        return frozenset(a.strip().lower() for a in raw if a and a.strip())


def parse_prodfix_config(raw: str | None) -> ProdfixRepoConfig:
    cfg = ProdfixRepoConfig()
    if not raw or not raw.strip():
        return cfg
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        cfg.issues.append(".ido.yml does not parse")
        return cfg
    block = data.get("prodfix") if isinstance(data, dict) else None
    if block is None:
        return cfg
    if not isinstance(block, dict):
        cfg.issues.append("prodfix must be a mapping")
        return cfg
    auto = block.get("auto_merge")
    if isinstance(auto, bool):
        cfg.auto_merge = auto
    elif auto is not None:
        cfg.issues.append("prodfix.auto_merge must be a boolean")
    cmd = block.get("test_command")
    if isinstance(cmd, str) and cmd.strip():
        try:
            cfg.test_command = shlex.split(cmd)[:50]
        except ValueError:
            cfg.issues.append("prodfix.test_command does not parse")
    elif isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd):
        cfg.test_command = list(cmd)[:50]
    elif cmd is not None:
        cfg.issues.append("prodfix.test_command must be a string or a list of strings")
    for key in ("required_checks", "required_check_apps", "risky_paths"):
        value = block.get(key)
        if value is None:
            continue
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            setattr(cfg, key, [v for v in value if v][:50])
        else:
            cfg.issues.append(f"prodfix.{key} must be a list of strings")
    return cfg


def load_prodfix_config(github: object, repo_full_name: str, ref: str) -> ProdfixRepoConfig:
    """`.ido.yml` at `ref`; missing file or any error = defaults (auto-merge off)."""
    try:
        raw = github.get_file_contents(repo_full_name, ".ido.yml", ref=ref)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - fail closed: defaults keep auto-merge off
        cfg = ProdfixRepoConfig()
        if getattr(exc, "status", None) != 404:
            cfg.issues.append(".ido.yml could not be read; auto-merge stays off")
        return cfg
    return parse_prodfix_config(raw)
