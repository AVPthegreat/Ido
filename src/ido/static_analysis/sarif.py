"""SARIF 2.1.0 -> StaticFinding (CodeQL output; any SARIF producer works).

Severity: CodeQL's `security-severity` (a CVSS-style score) when present,
else the result/rule level. CWE: the rule's `external/cwe/cwe-NNN` tags.
Evidence: the first code flow, compressed to "line N (step) -> ... -> sink",
which is the dataflow path that makes CodeQL findings explainable.
"""

from __future__ import annotations

import re

from ido.db.models import FindingCategory, FindingSeverity
from ido.static_analysis.models import StaticFinding, normalise_cwe

_LINK_RE = re.compile(r"\[([^\]]*)\]\(\d+\)")
_LEVEL_TO_SEVERITY = {
    "error": FindingSeverity.high,
    "warning": FindingSeverity.medium,
    "note": FindingSeverity.low,
    "none": FindingSeverity.low,
}
_MAX_FLOW_STEPS = 8


def severity_from_score(score: float) -> FindingSeverity:
    if score >= 9.0:
        return FindingSeverity.critical
    if score >= 7.0:
        return FindingSeverity.high
    if score >= 4.0:
        return FindingSeverity.medium
    return FindingSeverity.low


def _plain(text: str) -> str:
    """'depends on a [user-provided value](1).' -> 'depends on a user-provided value.'"""
    return " ".join(_LINK_RE.sub(r"\1", text).split())


def _rules_by_id(run: dict) -> dict[str, dict]:
    tool = run.get("tool") or {}
    out: dict[str, dict] = {}
    for component in [tool.get("driver") or {}, *(tool.get("extensions") or [])]:
        for rule in component.get("rules") or []:
            if "id" in rule:
                out[rule["id"]] = rule
    return out


def _uri(loc: dict) -> str:
    phys = loc.get("physicalLocation") or {}
    return str((phys.get("artifactLocation") or {}).get("uri", "")).removeprefix("./")


def _region(loc: dict) -> tuple[int, int]:
    region = (loc.get("physicalLocation") or {}).get("region") or {}
    start = int(region.get("startLine", 0) or 0)
    end = int(region.get("endLine", start) or start)
    return start, max(start, end)


def _flow(result: dict, file_path: str) -> tuple[list[str], list[int]]:
    """Compress the first thread flow into readable steps + their lines."""
    for code_flow in result.get("codeFlows") or []:
        for thread in code_flow.get("threadFlows") or []:
            steps: list[str] = []
            lines: list[int] = []
            last: tuple[str, int] | None = None
            for item in thread.get("locations") or []:
                loc = item.get("location") or {}
                path = _uri(loc)
                line, _ = _region(loc)
                if line < 1 or (path, line) == last:
                    continue
                last = (path, line)
                label = _plain(str((loc.get("message") or {}).get("text", "")))
                label = label.removeprefix("ControlFlowNode for ")
                if label == "ImportMember":
                    label = ""  # the `from x import y` step adds noise, not insight
                where = f"line {line}" if path == file_path else f"{path}:{line}"
                steps.append(f"{where} ({label[:60]})" if label else where)
                if path == file_path:
                    lines.append(line)
            if steps:
                if len(steps) > _MAX_FLOW_STEPS:
                    steps = steps[:2] + ["..."] + steps[-(_MAX_FLOW_STEPS - 3) :]
                return ["Dataflow: " + " -> ".join(steps)], lines
    return [], []


def parse_sarif(data: dict, *, tool: str, tool_version: str = "") -> list[StaticFinding]:
    findings: list[StaticFinding] = []
    seen: set[tuple[str, str, int]] = set()
    for run in data.get("runs") or []:
        driver = ((run.get("tool") or {}).get("driver")) or {}
        version = tool_version or str(driver.get("semanticVersion") or driver.get("version", ""))
        rules = _rules_by_id(run)
        for res in run.get("results") or []:
            rule_id = str(res.get("ruleId") or (res.get("rule") or {}).get("id") or "")
            locations = res.get("locations") or []
            if not rule_id or not locations:
                continue
            path = _uri(locations[0])
            start, end = _region(locations[0])
            if not path or path.startswith("/") or start < 1:
                continue
            key = (rule_id, path, start)
            if key in seen:
                continue
            seen.add(key)
            rule = rules.get(rule_id, {})
            props = rule.get("properties") or {}
            tags = [str(t) for t in props.get("tags") or []]
            cwe: list[str] = []
            for tag in tags:
                c = normalise_cwe(tag) if "cwe" in tag.lower() else None
                if c and c not in cwe:
                    cwe.append(c)
            score_raw = props.get("security-severity")
            level = str(
                res.get("level") or (rule.get("defaultConfiguration") or {}).get("level", "")
            ).lower()
            try:
                severity = severity_from_score(float(str(score_raw)))
            except (TypeError, ValueError):
                severity = _LEVEL_TO_SEVERITY.get(level, FindingSeverity.medium)
            category = (
                FindingCategory.security if "security" in tags else (FindingCategory.correctness)
            )
            title = str(
                (rule.get("shortDescription") or {}).get("text") or props.get("name") or rule_id
            )[:110]
            message = _plain(str((res.get("message") or {}).get("text", "")))
            full = str((rule.get("fullDescription") or {}).get("text", ""))
            if full and full not in message:
                message = f"{message} {full}".strip()
            evidence, flow_lines = _flow(res, path)
            precision = str(props.get("precision", "")).lower()
            findings.append(
                StaticFinding(
                    tool=tool,
                    tool_version=version,
                    rule_id=rule_id,
                    title=title,
                    message=message[:1500],
                    severity=severity,
                    category=category,
                    file_path=path,
                    line_start=start,
                    line_end=end,
                    cwe=cwe,
                    confidence={"very-high": "HIGH", "high": "HIGH", "medium": "MEDIUM"}.get(
                        precision, "LOW" if precision else "MEDIUM"
                    ),
                    evidence=evidence,
                    flow_lines=flow_lines,
                )
            )
    return findings
