"""Merge policy: a fix PR is ALWAYS opened; auto-merge only when every gate holds.

Gates (all must pass; docs/prodfix.md "Merge policy"):
  kill_switch_off      IDO_PRODFIX_KILL_SWITCH is false (read live at merge time)
  repo_opted_in        `.ido.yml` prodfix.auto_merge: true on the default branch
  confidence           score >= IDO_PRODFIX_AUTO_MERGE_THRESHOLD (default 0.90)
  no_risky_paths       no touched path matches the risky globs
  diff_small           fix changed lines <= IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES
  base_matches_deploy  the fixed file is the same at the deployed sha and at
                       the fix base (otherwise the proof ran on other code)
  ci_green             the required CI checks on the fix PR head all passed
                       (checked by the merge check, after the PR is opened)
  pr_untouched         the PR is open and its head is still Ido's own commit
                       (checked at merge time; GitHub also re-checks the sha)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

SUCCESS_CONCLUSIONS = {"success", "neutral", "skipped"}


@dataclass(frozen=True)
class Gate:
    name: str
    ok: bool
    detail: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class StaticFacts:
    kill_switch: bool
    opted_in: bool
    confidence: float
    threshold: float
    risky_paths: tuple[str, ...]
    changed_lines: int
    max_diff_lines: int
    base_matches_deploy: bool


def static_gates(f: StaticFacts) -> list[Gate]:
    """Every gate that can be decided before CI runs."""
    return [
        Gate(
            "kill_switch_off",
            not f.kill_switch,
            "auto-merge is disabled globally (kill switch)" if f.kill_switch else "off",
        ),
        Gate(
            "repo_opted_in",
            f.opted_in,
            "opted in" if f.opted_in else "repository has not set prodfix.auto_merge: true",
        ),
        Gate(
            "confidence",
            f.confidence >= f.threshold,
            f"{f.confidence:.2f} vs threshold {f.threshold:.2f}",
        ),
        Gate(
            "no_risky_paths",
            not f.risky_paths,
            "none" if not f.risky_paths else "touches " + ", ".join(f.risky_paths),
        ),
        Gate(
            "diff_small",
            f.changed_lines <= f.max_diff_lines,
            f"{f.changed_lines} changed lines vs limit {f.max_diff_lines}",
        ),
        Gate(
            "base_matches_deploy",
            f.base_matches_deploy,
            "same file at deploy and at fix base"
            if f.base_matches_deploy
            else "the file changed since the deployed commit",
        ),
    ]


@dataclass(frozen=True)
class CiState:
    state: str  # green | pending | red | none
    detail: str


def ci_state(runs: list[dict], statuses: list[dict], required: list[str]) -> CiState:
    """Fold check runs + commit statuses into one state.

    With `required` names, only those count, and a required name not reported
    yet is pending. Without them, every reported check counts, and no checks
    at all is `none` (never green: a repo without CI can not be auto-merged).
    """
    results: dict[str, str] = {}
    for run in runs:
        name = str(run.get("name") or "")
        if run.get("status") != "completed":
            res = "pending"
        elif run.get("conclusion") in SUCCESS_CONCLUSIONS:
            res = "pass"
        else:
            res = "fail"
        # several runs of one name (re-runs): any failure or pending wins
        prev = results.get(name)
        results[name] = res if prev in (None, "pass") else prev
    for st in statuses:
        name = str(st.get("context") or "")
        state = st.get("state")
        res = "pass" if state == "success" else "pending" if state == "pending" else "fail"
        prev = results.get(name)
        results[name] = res if prev in (None, "pass") else prev

    names = required or sorted(results)
    if not names:
        return CiState("none", "no CI checks reported")
    failed = [n for n in names if results.get(n) == "fail"]
    pending = [n for n in names if results.get(n) in (None, "pending")]
    if failed:
        return CiState("red", "failed: " + ", ".join(failed))
    if pending:
        return CiState("pending", "waiting for: " + ", ".join(pending))
    return CiState("green", "passed: " + ", ".join(names))
