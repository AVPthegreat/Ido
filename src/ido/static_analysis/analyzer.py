"""StaticAnalyzer (spec LLD: run_semgrep(files), run_codeql(files),
normalize_findings(raw_output)).

Runs the enabled tools over the PR head's changed files, in parallel, each
isolated: a tool that is missing, crashes or times out yields a ToolRun with
that status and no findings; the review goes on. Results are then placed
against the diff:

  reportable    anchored inside a changed hunk AND caused by this PR (the
                reported lines, or for CodeQL any dataflow step, touch a '+'
                line) -> becomes an inline finding
  touched_only  anywhere else in a touched file -> stored and counted in the
                summary, never posted inline (pre-existing debt is not this
                PR's fault, and GitHub cannot anchor outside hunks anyway)
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from ido.review.diffmodel import FileDiff
from ido.static_analysis.codeql import run_codeql
from ido.static_analysis.models import StaticFinding, StaticReport, ToolRun
from ido.static_analysis.semgrep import run_semgrep
from ido.static_analysis.workspace import materialize

log = logging.getLogger(__name__)


@dataclass
class AnalyzerConfig:
    semgrep_enabled: bool = True
    semgrep_bin: str = "semgrep"
    semgrep_extra_configs: list[str] = field(default_factory=list)
    semgrep_timeout: float = 60.0
    codeql_enabled: bool = False
    codeql_bin: str = "codeql"
    codeql_timeout: float = 300.0
    codeql_threads: int = 2
    codeql_ram_mb: int = 4096
    max_files: int = 60
    max_file_bytes: int = 512_000

    @classmethod
    def from_settings(cls, settings) -> AnalyzerConfig:  # noqa: ANN001 - ido Settings
        return cls(
            semgrep_enabled=settings.semgrep_enabled,
            semgrep_bin=settings.semgrep_bin,
            semgrep_extra_configs=[
                c.strip() for c in settings.semgrep_extra_configs.split(",") if c.strip()
            ],
            semgrep_timeout=settings.semgrep_timeout,
            codeql_enabled=settings.codeql_enabled,
            codeql_bin=settings.codeql_bin,
            codeql_timeout=settings.codeql_timeout,
            codeql_threads=settings.codeql_threads,
            codeql_ram_mb=settings.codeql_ram_mb,
            max_files=settings.max_files,
            max_file_bytes=settings.static_max_file_bytes,
        )


def place_in_diff(findings: list[StaticFinding], files: list[FileDiff]) -> list[StaticFinding]:
    """Set in_hunk / on_changed_line / flow_touches_change; drop untouched files."""
    by_path = {f.new_path: f for f in files}
    placed: list[StaticFinding] = []
    for f in findings:
        fdiff = by_path.get(f.file_path)
        if fdiff is None:
            continue  # only files the PR touched are this review's business
        changed = fdiff.all_changed_new_lines()
        f.in_hunk = fdiff.is_new_side_range(f.line_start, f.line_end)
        if not f.in_hunk:
            # multi-line matches (e.g. a call with a callback) anchor on their
            # first line, which is where the inline comment goes
            f.in_hunk = fdiff.is_new_side_range(f.line_start, f.line_start)
            if f.in_hunk:
                f.line_end = f.line_start
        f.on_changed_line = any(n in changed for n in range(f.line_start, f.line_end + 1))
        f.flow_touches_change = any(n in changed for n in f.flow_lines)
        placed.append(f)
    return placed


class StaticAnalyzer:
    def __init__(self, config: AnalyzerConfig) -> None:
        self.config = config

    # -- spec interface -----------------------------------------------------
    def run_semgrep(self, workdir: Path, files: list[str]) -> tuple[ToolRun, list[StaticFinding]]:
        if not self.config.semgrep_enabled:
            return ToolRun(tool="semgrep", status="skipped", error="disabled"), []
        return run_semgrep(
            workdir,
            files,
            binary=self.config.semgrep_bin,
            extra_configs=self.config.semgrep_extra_configs,
            timeout=self.config.semgrep_timeout,
        )

    def run_codeql(self, workdir: Path, files: list[str]) -> tuple[ToolRun, list[StaticFinding]]:
        if not self.config.codeql_enabled:
            return ToolRun(tool="codeql", status="skipped", error="disabled"), []
        return run_codeql(
            workdir,
            files,
            binary=self.config.codeql_bin,
            timeout=self.config.codeql_timeout,
            threads=self.config.codeql_threads,
            ram_mb=self.config.codeql_ram_mb,
        )

    @staticmethod
    def normalize_findings(raw: list[StaticFinding], files: list[FileDiff]) -> list[StaticFinding]:
        return place_in_diff(raw, files)

    # -- whole stage -----------------------------------------------------------
    def analyze(self, files: list[FileDiff], fetch: Callable[[str], str]) -> StaticReport:
        """Materialise, run every enabled tool in parallel, place. Never raises."""
        report = StaticReport()
        jobs: list[Callable[[Path, list[str]], tuple[ToolRun, list[StaticFinding]]]] = []
        if self.config.semgrep_enabled:
            jobs.append(self.run_semgrep)
        if self.config.codeql_enabled:
            jobs.append(self.run_codeql)
        if not jobs:
            report.runs = [
                ToolRun(tool="semgrep", status="skipped", error="disabled"),
                ToolRun(tool="codeql", status="skipped", error="disabled"),
            ]
            return report
        with tempfile.TemporaryDirectory(prefix="ido-static-") as tmp:
            ws = materialize(
                files,
                fetch,
                Path(tmp),
                max_files=self.config.max_files,
                max_bytes=self.config.max_file_bytes,
            )
            report.files_scanned = len(ws.written)
            raw: list[StaticFinding] = []
            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                futures = [pool.submit(job, ws.root, ws.written) for job in jobs]
                for fut in futures:
                    try:
                        run, found = fut.result()
                    except Exception as exc:  # noqa: BLE001 - never fail the review
                        log.exception("static tool crashed")
                        run, found = ToolRun(tool="unknown", status="failed", error=str(exc)), []
                    report.runs.append(run)
                    raw.extend(found)
        if not self.config.semgrep_enabled:
            report.runs.insert(0, ToolRun(tool="semgrep", status="skipped", error="disabled"))
        if not self.config.codeql_enabled:
            report.runs.append(ToolRun(tool="codeql", status="skipped", error="disabled"))
        report.findings = self.normalize_findings(raw, files)
        return report
