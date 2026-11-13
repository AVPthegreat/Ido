"""Semgrep runner + normaliser (spec TR-004, StaticAnalyzer.run_semgrep).

Runs the pinned Semgrep CLI as a subprocess over the materialised PR files
with Ido's curated rules (rules/*.yml: OWASP Top 10 injection classes and
hardcoded secrets for Python, JS/TS, Java, Go), offline and with metrics off.
Extra configs (e.g. registry packs such as p/owasp-top-ten) can be added via
IDO_SEMGREP_EXTRA_CONFIGS; those need network access to semgrep.dev.

Semgrep JSON -> StaticFinding: rule id (path prefix stripped), severity from
the rule level, CWE/OWASP from rule metadata, file/line from the match.
"""

from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path

from ido.db.models import FindingCategory, FindingSeverity
from ido.static_analysis.models import StaticFinding, ToolRun, normalise_cwe
from ido.static_analysis.proc import ToolMissing, ToolTimeout, clean_env, run_tool, short_error

SEMGREP_VERSION = "1.180.0"  # pinned; installed by infra/docker/Dockerfile and CI
RULES_DIR = Path(__file__).parent / "rules"

_LEVEL_TO_SEVERITY = {
    "ERROR": FindingSeverity.high,
    "WARNING": FindingSeverity.medium,
    "INFO": FindingSeverity.low,
}
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")
_MAX_EVIDENCE_LINE = 200


def bundled_rule_files() -> list[Path]:
    return sorted(RULES_DIR.glob("*.yml"))


def _strip_rule_prefix(check_id: str) -> str:
    """Semgrep prefixes local rule ids with the config file's dotted folder."""
    prefix = ".".join(RULES_DIR.resolve().parts[1:]) + "."
    if check_id.startswith(prefix):
        return check_id[len(prefix) :]
    return check_id


def _category(meta: dict) -> FindingCategory:
    raw = str(meta.get("ido_category") or meta.get("category") or "security").lower()
    try:
        return FindingCategory(raw)
    except ValueError:
        return FindingCategory.security


def _cwe_list(meta: dict) -> list[str]:
    raw = meta.get("cwe") or []
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        c = normalise_cwe(str(item))
        if c and c not in out:
            out.append(c)
    return out


def _title(rule_id: str, message: str) -> str:
    first = message.strip().split(". ")[0].strip()
    if len(first) > 110:
        first = first[:107].rstrip() + "..."
    return first or rule_id


def parse_semgrep_json(data: dict, *, tool_version: str) -> list[StaticFinding]:
    """Normalise `semgrep --json` output. Duplicate matches collapse."""
    findings: list[StaticFinding] = []
    seen: set[tuple[str, str, int]] = set()
    for res in data.get("results", []):
        extra = res.get("extra") or {}
        meta = extra.get("metadata") or {}
        rule_id = _strip_rule_prefix(str(res.get("check_id", "")))
        path = str(res.get("path") or "").removeprefix("./")
        if path.startswith("/"):
            continue  # never trust absolute paths from tool output
        start = int((res.get("start") or {}).get("line", 0) or 0)
        end = int((res.get("end") or {}).get("line", start) or start)
        if not rule_id or not path or start < 1:
            continue
        key = (rule_id, path, start)
        if key in seen:
            continue
        seen.add(key)
        message = " ".join(str(extra.get("message", "")).split())
        secret = bool(meta.get("ido_secret"))
        evidence: list[str] = []
        if not secret:
            line = str(extra.get("lines", "")).strip().splitlines()
            if line and line[0] != "requires login":
                evidence.append(line[0].strip()[:_MAX_EVIDENCE_LINE])
        severity = _LEVEL_TO_SEVERITY.get(str(extra.get("severity", "")).upper())
        findings.append(
            StaticFinding(
                tool="semgrep",
                tool_version=tool_version,
                rule_id=rule_id,
                title=_title(rule_id, message),
                message=message,
                severity=severity or FindingSeverity.medium,
                category=_category(meta),
                file_path=path,
                line_start=start,
                line_end=max(end, start),
                cwe=_cwe_list(meta),
                owasp=str(meta.get("owasp", ""))[:120],
                confidence=str(meta.get("confidence", "MEDIUM")).upper(),
                evidence=evidence,
                secret=secret,
            )
        )
    return findings


def _semgrep_env() -> dict[str, str]:
    return {
        "SEMGREP_SEND_METRICS": "off",
        "SEMGREP_ENABLE_VERSION_CHECK": "0",
        "SEMGREP_SETTINGS_FILE": "/dev/null",
    }


def run_semgrep(
    workdir: Path,
    targets: list[str],
    *,
    binary: str = "semgrep",
    extra_configs: list[str] | None = None,
    timeout: float = 60.0,
    per_file_timeout: int = 15,
    jobs: int = 2,
) -> tuple[ToolRun, list[StaticFinding]]:
    """Scan `targets` (paths relative to workdir). Never raises."""
    run = ToolRun(tool="semgrep", status="ok", pinned_version=SEMGREP_VERSION)
    if not targets:
        run.status = "skipped"
        run.error = "no files to scan"
        return run, []
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="ido-semgrep-home-") as home:
            env = clean_env(Path(home), _semgrep_env())
            version_res = run_tool(
                [binary, "--version"], timeout=min(30.0, timeout), cwd=workdir, env=env
            )
            m = _VERSION_RE.search(version_res.stdout)
            run.version = m.group(1) if m else ""
            argv = [binary, "scan", "--json", "--metrics=off", "--disable-version-check"]
            argv += ["--no-git-ignore", "--quiet", f"--timeout={per_file_timeout}"]
            argv += ["--timeout-threshold=3", f"--jobs={jobs}", "--max-target-bytes=1000000"]
            for cfg in bundled_rule_files():
                argv += ["--config", str(cfg.resolve())]
            for extra in extra_configs or []:
                argv += ["--config", extra]
            argv += ["--", *targets]
            remaining = max(5.0, timeout - (time.monotonic() - started))
            res = run_tool(argv, timeout=remaining, cwd=workdir, env=env)
    except ToolMissing as exc:
        run.status = "unavailable"
        run.error = f"semgrep binary not found: {exc}"
        return run, []
    except ToolTimeout as exc:
        run.status = "timeout"
        run.error = str(exc)
        run.duration_s = time.monotonic() - started
        return run, []
    except Exception as exc:  # noqa: BLE001 - failure isolation
        run.status = "failed"
        run.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        run.duration_s = time.monotonic() - started
        return run, []
    run.duration_s = time.monotonic() - started

    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        run.status = "failed"
        run.error = f"unparseable output (exit {res.returncode}): {short_error(res.stderr)}"
        return run, []
    if res.returncode not in (0, 1) and not data.get("results"):
        run.status = "failed"
        errs = data.get("errors") or []
        detail = errs[0].get("message", "") if errs and isinstance(errs[0], dict) else ""
        run.error = f"exit {res.returncode}: {short_error(detail or res.stderr)}"
        return run, []
    findings = parse_semgrep_json(data, tool_version=run.version)
    run.raw_findings = len(findings)
    errs = data.get("errors") or []
    if errs:
        run.error = f"{len(errs)} partial error(s) (e.g. a file failed to parse)"
    return run, findings
