"""CodeQL runner (spec TR-004, StaticAnalyzer.run_codeql).

For each supported language present in the PR's changed files, build a
CodeQL database from the materialised head files (no build step: Python and
JavaScript/TypeScript are extracted from source), run the language's
`security-extended` suite and parse the SARIF into StaticFindings with the
dataflow path as evidence.

Heavy by nature (a JVM, ~1 GB bundle, 10-40 s per language on a small PR),
so it is OFF unless IDO_CODEQL_ENABLED=true, and bounded by one overall
deadline (IDO_CODEQL_TIMEOUT). Pinned to the bundle version below.

Limitation, stated plainly: the database holds only the PR's changed files
at head, so dataflow that crosses into unchanged files is not seen.
"""

from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path, PurePosixPath

from ido.static_analysis.models import StaticFinding, ToolRun
from ido.static_analysis.proc import ToolMissing, ToolTimeout, clean_env, run_tool, short_error
from ido.static_analysis.sarif import parse_sarif

CODEQL_VERSION = "2.27.3"  # pinned bundle: github/codeql-action codeql-bundle-v2.27.3

# extension -> CodeQL extractor language
LANGUAGE_BY_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "javascript",
    ".tsx": "javascript",
}
SUITES = {
    "python": "codeql/python-queries:codeql-suites/python-security-extended.qls",
    "javascript": "codeql/javascript-queries:codeql-suites/javascript-security-extended.qls",
}
_VERSION_RE = re.compile(r"release (\d+\.\d+\.\d+)")


def languages_for(paths: list[str]) -> list[str]:
    langs: list[str] = []
    for p in paths:
        lang = LANGUAGE_BY_EXT.get(PurePosixPath(p).suffix.lower())
        if lang and lang not in langs:
            langs.append(lang)
    return langs


def run_codeql(
    workdir: Path,
    targets: list[str],
    *,
    binary: str = "codeql",
    timeout: float = 300.0,
    threads: int = 2,
    ram_mb: int = 4096,
) -> tuple[ToolRun, list[StaticFinding]]:
    """Analyse `workdir` per supported language. Never raises."""
    run = ToolRun(tool="codeql", status="ok", pinned_version=CODEQL_VERSION)
    langs = [lang for lang in languages_for(targets) if lang in SUITES]
    run.languages = langs
    if not langs:
        run.status = "skipped"
        run.error = "no CodeQL-supported files (python, javascript/typescript) changed"
        return run, []
    started = time.monotonic()
    deadline = started + timeout
    findings: list[StaticFinding] = []
    errors: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="ido-codeql-") as tmp:
            tmp_path = Path(tmp)
            env = clean_env(tmp_path / "home", {"CODEQL_ALLOW_INSTALLATION_ANYWHERE": "true"})
            (tmp_path / "home").mkdir()
            ver = run_tool([binary, "version"], timeout=60, cwd=tmp_path, env=env)
            m = _VERSION_RE.search(ver.stdout)
            run.version = m.group(1) if m else ""
            for lang in langs:
                db = tmp_path / f"db-{lang}"
                sarif = tmp_path / f"{lang}.sarif"
                create = [
                    binary,
                    "database",
                    "create",
                    str(db),
                    f"--language={lang}",
                    f"--source-root={workdir}",
                    f"--threads={threads}",
                    "--overwrite",
                    "--quiet",
                ]
                res = run_tool(create, timeout=_left(deadline), cwd=tmp_path, env=env)
                if res.returncode != 0:
                    errors.append(f"{lang} database: {short_error(res.stderr)}")
                    continue
                analyze = [
                    binary,
                    "database",
                    "analyze",
                    str(db),
                    SUITES[lang],
                    "--format=sarif-latest",
                    f"--output={sarif}",
                    f"--threads={threads}",
                    f"--ram={ram_mb}",
                    "--no-print-diagnostics-summary",
                    "--no-print-metrics-summary",
                    "--quiet",
                ]
                res = run_tool(analyze, timeout=_left(deadline), cwd=tmp_path, env=env)
                if res.returncode != 0 or not sarif.exists():
                    errors.append(f"{lang} analyze: {short_error(res.stderr)}")
                    continue
                data = json.loads(sarif.read_text(encoding="utf-8"))
                findings.extend(parse_sarif(data, tool="codeql", tool_version=run.version))
    except ToolMissing as exc:
        run.status = "unavailable"
        run.error = f"codeql binary not found: {exc}"
        return run, []
    except ToolTimeout as exc:
        run.status = "timeout"
        run.error = str(exc)
        run.duration_s = time.monotonic() - started
        return run, findings  # languages finished before the deadline still count
    except Exception as exc:  # noqa: BLE001 - failure isolation
        run.status = "failed"
        run.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        run.duration_s = time.monotonic() - started
        return run, []
    run.duration_s = time.monotonic() - started
    run.raw_findings = len(findings)
    if errors:
        run.error = "; ".join(errors)[:300]
        if len(errors) == len(langs):
            run.status = "failed"
    return run, findings


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 1:
        raise ToolTimeout("codeql overall deadline reached")
    return left
