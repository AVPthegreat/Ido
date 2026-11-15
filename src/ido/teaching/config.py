"""Teaching-mode settings: the `.ido.yml` keys, the organisation overlay and the
snapshot kept on the repository row.

```yaml
mode: teaching                 # review (default) | teaching
level: beginner                # beginner | intermediate (default) | advanced
concepts_link_base: https://example.edu/concepts/   # default: Ido's own glossary page
reveal_fix_after: never        # hours (0-8760) or never (default)
instructors: [prof-rao, ta-meena]   # GitHub logins; default: any writer who is not the PR author
batch: cse-2026-a              # this repository's batch label
batches:                       # or per student, for a shared class repository
  cse-2026-a: [alice, bob]
  cse-2026-b: [carol]
```

Where the settings come from, strongest first:

1. The organisation's `.github` repository (`<owner>/.github/.ido.yml`), when it
   says `mode: teaching`. Students usually have write access to their own
   assignment repositories (GitHub Classroom), so a repository-level file
   could switch teaching mode off or name the student an instructor. When the
   organisation turns teaching mode on, every teaching key comes from the
   organisation file and the repository's own teaching keys are ignored.
2. The repository's `.ido.yml` (default branch).
3. When GitHub cannot be read (an error other than "not found"), the snapshot
   saved on the repository row by the last review: a transient error never
   turns a teaching repository into one that posts full fixes.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

LEVELS = ("beginner", "intermediate", "advanced")
MODES = ("review", "teaching")
MAX_REVEAL_HOURS = 24 * 365
_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_BATCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")
# a link base is printed into PR comments: https only, no spaces, quotes,
# brackets or markdown characters that could break out of the link
_LINK_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~/%#?=&+-]*)?$")
MAX_BATCH_STUDENTS = 2000
DEFAULT_BATCH_TOPIC_PREFIX = "batch-"


@dataclass
class TeachingConfig:
    level: str = "intermediate"
    concepts_link_base: str | None = None  # None = Ido's dashboard glossary
    reveal_fix_after_hours: float | None = None  # None = never
    instructors: list[str] = field(default_factory=list)  # lowercase logins (pinned to ids)
    instructor_ids: list[int] = field(default_factory=list)  # GitHub numeric account ids
    batch: str | None = None
    batches: dict[str, str] = field(default_factory=dict)  # lowercase login -> batch
    source: str = "repository"  # repository | organisation | snapshot
    origin: str = "repository"  # where the settings were written: repository | organisation

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": "teaching",
            "level": self.level,
            "concepts_link_base": self.concepts_link_base,
            "reveal_fix_after_hours": self.reveal_fix_after_hours,
            "instructors": self.instructors,
            "instructor_ids": self.instructor_ids,
            "batch": self.batch,
            "batches": self.batches,
            "source": self.source,
            "origin": self.origin,
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> TeachingConfig | None:
        if not isinstance(data, dict) or data.get("mode") != "teaching":
            return None
        reveal = data.get("reveal_fix_after_hours")
        return cls(
            level=str(data["level"]) if data.get("level") in LEVELS else "intermediate",
            concepts_link_base=data.get("concepts_link_base")
            if isinstance(data.get("concepts_link_base"), str)
            and _LINK_RE.match(data["concepts_link_base"])
            else None,
            reveal_fix_after_hours=float(reveal) if isinstance(reveal, int | float) else None,
            instructors=[str(x).lower() for x in data.get("instructors") or []],
            instructor_ids=[
                int(x)
                for x in data.get("instructor_ids") or []
                if isinstance(x, int) and not isinstance(x, bool) and x > 0
            ],
            batch=data.get("batch") if isinstance(data.get("batch"), str) else None,
            batches={str(k).lower(): str(v) for k, v in (data.get("batches") or {}).items()},
            source="snapshot",
            origin="organisation"
            if "organisation" in (data.get("origin"), data.get("source"))
            else "repository",
        )


_ID_RE = re.compile(r"^id:\s*(\d{1,12})$")


def _instructor_entry(v: Any) -> int | str | None:
    """An `instructors` entry: a GitHub numeric account id (preferred: `123`,
    `"id:123"` or `{id: 123}`) or a login (lowercased). None = invalid."""
    if isinstance(v, dict) and set(v) == {"id"}:
        v = v["id"]
    if isinstance(v, int) and not isinstance(v, bool):
        return v if v > 0 else None
    if isinstance(v, str):
        m = _ID_RE.match(v.strip())
        if m:
            return int(m.group(1)) or None
        if _LOGIN_RE.match(v):
            return v.lower()
    return None


def parse_teaching(data: dict[str, Any], issues: list[str]) -> TeachingConfig | None:
    """The teaching block of one parsed `.ido.yml` mapping. None = review mode.
    Bad values fall back to the strict default and are reported in `issues`."""
    mode = data.get("mode")
    if mode is None or mode == "review":
        return None
    if mode != "teaching":
        issues.append(f"mode must be one of {list(MODES)}")
        return None
    t = TeachingConfig()

    level = data.get("level")
    if level is None:
        pass
    elif level in LEVELS:
        t.level = level
    else:
        issues.append(f"level must be one of {list(LEVELS)}")

    link = data.get("concepts_link_base")
    if link is None:
        pass
    elif isinstance(link, str) and len(link) <= 300 and _LINK_RE.match(link):
        t.concepts_link_base = link
    else:
        issues.append("concepts_link_base must be an https:// URL without spaces or quotes")

    reveal = data.get("reveal_fix_after")
    if reveal is None or reveal == "never":
        pass
    elif (
        isinstance(reveal, int | float)
        and not isinstance(reveal, bool)
        and 0 <= float(reveal) <= MAX_REVEAL_HOURS
    ):
        t.reveal_fix_after_hours = float(reveal)
    else:
        issues.append(f"reveal_fix_after must be hours (0..{MAX_REVEAL_HOURS}) or never")

    instructors = data.get("instructors")
    if instructors is None:
        pass
    elif isinstance(instructors, list) and all(
        _instructor_entry(v) is not None for v in instructors
    ):
        entries = [_instructor_entry(v) for v in instructors]
        t.instructors = sorted({e for e in entries if isinstance(e, str)})
        t.instructor_ids = sorted({e for e in entries if isinstance(e, int)})
    else:
        issues.append("instructors must be a list of GitHub logins or numeric account ids")

    batch = data.get("batch")
    if batch is None:
        pass
    elif isinstance(batch, str) and _BATCH_RE.match(batch):
        t.batch = batch
    else:
        issues.append("batch must be a short label (letters, digits, space, _ . -)")

    batches = data.get("batches")
    if batches is None:
        pass
    elif isinstance(batches, dict):
        mapping: dict[str, str] = {}
        for label, logins in batches.items():
            if not (isinstance(label, str) and _BATCH_RE.match(label)):
                issues.append(f"batches: bad batch label {str(label)[:40]!r}")
                continue
            if not (isinstance(logins, list) and all(isinstance(v, str) for v in logins)):
                issues.append(f"batches: {label} must list GitHub logins")
                continue
            for login in logins:
                if _LOGIN_RE.match(login) and len(mapping) < MAX_BATCH_STUDENTS:
                    mapping.setdefault(login.lower(), label)
        t.batches = mapping
    else:
        issues.append("batches must map a batch label to a list of GitHub logins")
    return t


# --- organisation overlay -------------------------------------------------------------

_ORG_TTL_SECONDS = 600.0
_org_cache: dict[str, tuple[float, str | None]] = {}
_org_lock = Lock()


def clear_org_cache() -> None:
    with _org_lock:
        _org_cache.clear()


def _org_file(github: Any, owner: str) -> str | None:
    """`<owner>/.github/.ido.yml`, cached per owner for 10 minutes (misses too).
    Raises on errors other than "not found" so the caller can fail closed."""
    from ido.github.client import GitHubError

    now = time.monotonic()
    with _org_lock:
        hit = _org_cache.get(owner.lower())
        if hit is not None and now - hit[0] < _ORG_TTL_SECONDS:
            return hit[1]
    try:
        raw: str | None = github.get_file_contents(f"{owner}/.github", ".ido.yml")
    except GitHubError as exc:
        if exc.status != 404:
            raise
        raw = None
    with _org_lock:
        _org_cache[owner.lower()] = (now, raw)
    return raw


def org_repo_installed(session: Any, repository: Any) -> bool:
    """Is `<owner>/.github` an active repository of this repository's installation?
    If not, Ido cannot read the organisation file: a 404 then means "no access",
    not "no file"."""
    from sqlalchemy import func, select

    from ido.db.models import Repository

    owner = repository.full_name.split("/", 1)[0]
    found = session.scalar(
        select(Repository.id).where(
            func.lower(Repository.full_name) == f"{owner}/.github".lower(),
            Repository.installation_id == repository.installation_id,
            Repository.is_active.is_(True),
        )
    )
    return found is not None


def resolve_teaching(
    github: Any,
    repo_full_name: str,
    cfg: Any,
    snapshot: dict | None,
    *,
    org_access: bool | None = None,
) -> None:
    """Set `cfg.teaching` from the organisation, the repository or the snapshot
    (module docstring). Never raises: an unreadable source keeps the snapshot.

    `org_access=False`: the organisation's `.github` repository is not in this
    installation, so its file cannot be read. Teaching settings the organisation
    set before are kept (fail closed) and the gap is recorded as a config issue.
    """
    import yaml

    owner = repo_full_name.split("/", 1)[0]
    try:
        _apply(cfg, yaml, github, owner, snapshot, org_access)
    finally:
        t = cfg.teaching
        if t is not None and t.origin != "organisation" and t.concepts_link_base:
            # links printed into students' PRs: only the organisation may choose them
            t.concepts_link_base = None
            cfg.issues.append("concepts_link_base is honoured only in the organisation file")


def _apply(
    cfg: Any, yaml: Any, github: Any, owner: str, snapshot: dict | None, org_access: bool | None
) -> None:
    # Always try to read the organisation file (a missed installation webhook
    # must not hide a readable file); `org_access` only says what a 404 means:
    # with .github outside the installation it is "no access", not "no file".
    try:
        raw = _org_file(github, owner)
        org_failed = False
    except Exception:  # noqa: BLE001 - unknown: fall back to the snapshot below
        raw, org_failed = None, True
    no_access = raw is None and not org_failed and org_access is False
    if raw:
        try:
            data = yaml.safe_load(raw) or {}
        except yaml.YAMLError:
            data = {}
            cfg.issues.append("organisation .github/.ido.yml: yaml parse error")
        if isinstance(data, dict) and data.get("mode") == "teaching":
            org_issues: list[str] = []
            org = parse_teaching(data, org_issues)
            cfg.issues.extend(f"organisation .ido.yml: {i}" for i in org_issues)
            if org is not None:
                if cfg.teaching is not None and cfg.teaching.batch and not org.batch:
                    org.batch = cfg.teaching.batch  # a label only; never loosens anything
                org.source = "organisation"
                org.origin = "organisation"
                cfg.teaching = org
                return
    prior_snap = TeachingConfig.from_snapshot(snapshot or {})
    if no_access:
        if prior_snap is not None and prior_snap.origin == "organisation":
            cfg.teaching = prior_snap
            cfg.issues.append(
                f"{owner}/.github is not in this installation: kept the organisation's "
                "last known teaching settings"
            )
            return
        if cfg.teaching is not None:
            cfg.issues.append(
                f"teaching mode is set only in this repository; install Ido on {owner}/.github "
                "and set it there so students cannot change it"
            )
    if (org_failed or getattr(cfg, "load_failed", False)) and snapshot:
        prior = TeachingConfig.from_snapshot(snapshot)
        if prior is not None and (cfg.teaching is None or org_failed):
            cfg.teaching = prior
            cfg.issues.append("teaching settings: GitHub unreadable, kept the last known ones")


def batch_from_topics(topics: Any, prefix: str = DEFAULT_BATCH_TOPIC_PREFIX) -> str | None:
    """The first repository topic `batch-<label>` gives the repository's batch."""
    if not isinstance(topics, list):
        return None
    for topic in topics:
        if isinstance(topic, str) and topic.startswith(prefix) and len(topic) > len(prefix):
            label = topic[len(prefix) :]
            if _BATCH_RE.match(label):
                return label
    return None


def save_snapshot(repository: Any, teaching: TeachingConfig | None, topics: Any) -> None:
    """Keep the effective teaching settings on the repository row (faculty view
    filters, the /ido fix gate when GitHub is unreadable). Review mode clears it."""
    config = dict(repository.config or {})
    if teaching is None:
        if "teaching" not in config:
            return
        config["teaching"] = {"mode": "review"}
    else:
        snap = teaching.to_dict()
        snap["topic_batch"] = batch_from_topics(topics)
        # instructor logins pinned to GitHub account ids (ido.teaching.gating): keep
        # the pins of logins still listed, so a renamed login cannot be re-registered
        prev = config.get("teaching")
        old: dict[str, Any] = prev if isinstance(prev, dict) else {}
        raw_pins = old.get("instructor_pins")
        pins: dict[str, Any] = raw_pins if isinstance(raw_pins, dict) else {}
        snap["instructor_pins"] = {k: v for k, v in pins.items() if k in teaching.instructors}
        config["teaching"] = snap
    repository.config = config


def snapshot_of(repository: Any) -> dict[str, Any]:
    data = (repository.config or {}).get("teaching") if repository is not None else None
    return data if isinstance(data, dict) else {}
