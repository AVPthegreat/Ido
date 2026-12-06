"""Production incident worker: diagnose -> fix -> prove -> score -> PR -> merge check.

`run_prodfix(incident_id)` (fix queue) works one new incident:
  1. resolve the repository (must be installed and active) and its default
     branch head = the fix base; the deployed sha is the error's release,
     which must be a commit on the default branch (an unknown release is
     refused; no release = the base, and the fix is a PR only)
  2. map frames to files at the deployed sha (each examined app frame must
     be a file:line there); find the suspect commit + PR; record how far
     the error itself is trusted (ido.prodfix.trust)
  3. one model call: root cause + minimal patch + regression test
  4. the existing fix validation chain (size, single file, shape, real
     `git apply`, syntax) on the patch against the fix base
  5. prove in the sandbox: test fails before, passes after; repo tests
  6. an independent verifier call
  7. score (ido.prodfix.confidence) and static merge gates (ido.prodfix.policy)
  8. ALWAYS open the PR from a new ido/fix/prod-* branch (never a user
     branch); all gates green so far -> wait for CI, else leave it for a human

`run_prodfix_merge_check(incident_id)` (scheduled) re-reads the kill switch
(database, live) and the repo's opt-in, checks the PR head is still Ido's
commit, folds the REQUIRED CI checks, and only when everything is green
re-reads the kill switch, the PR head and the checks once more right before
the merge call, which is pinned to the head sha (GitHub refuses a head that
moved). Every merge writes the audit log, comments the evidence on the PR
and pushes a ready revert branch (the merged patch reverse-applied) with a
one-click "open revert PR" link.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings, get_settings
from ido.db.models import Repository
from ido.db.models_prodfix import IncidentStatus, ProductionIncident
from ido.fixes.paths import repo_path_problem
from ido.fixes.push import push_files_branch
from ido.fixes.service import apply_preview
from ido.fixes.worker import normalize_patch, reverse_apply, validate_patch
from ido.github.client import GitHubError
from ido.github.render_guard import guard
from ido.github.sanitize import code_span, one_line
from ido.llm.prompts import load_prompt
from ido.prodfix.confidence import Signals, explain, score
from ido.prodfix.config import (
    PRODFIX_JOB_SLACK_SECONDS,
    PRODFIX_JOB_TIMEOUT_SECONDS,
    PRODFIX_MAX_RUNS,
    ProdfixRepoConfig,
    load_prodfix_config,
)
from ido.prodfix.crashsite import CrashSite
from ido.prodfix.events import Frame
from ido.prodfix.killswitch import kill_switch_state
from ido.prodfix.locate import MappedFrame, Suspect, find_suspect, map_frames
from ido.prodfix.policy import (
    Gate,
    StaticFacts,
    auto_merge_path_problem,
    ci_state,
    fix_target_problem,
    language_problem,
    patch_construct_problems,
    static_gates,
)
from ido.prodfix.prove import VET_VERSION, Proof, Runner, default_runner, prove_fix
from ido.prodfix.sandbox import SandboxConfig
from ido.prodfix.schema import FixVerdict, ProdFixOutput
from ido.prodfix.testpaths import regression_test_path_problem
from ido.prodfix.trust import (
    TrustCheck,
    frames_check,
    freshness_check,
    origin_check,
    release_check,
)

logger = logging.getLogger("ido.prodfix.worker")

ACTOR = "ido-prodfix"
MAX_TEST_LINES = 300
# the error message often carries end-user input: keep only what diagnosis needs
MAX_PROMPT_MESSAGE = 500


# bumped when the construct rule gets stricter; older verdicts do not count
CONSTRUCTS_VERSION = 2  # 2 = function-scope check (ido.prodfix.scope)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _inline(text: str, cap: int = 300) -> str:
    """Untrusted text for one markdown line: sanitized, single line, no table pipes.

    ``one_line`` keeps code spans as code (an earlier version turned backticks
    into quotes after sanitizing, which made ``@x`` inside a span live text)."""
    return one_line(str(text), cap)


def merge_commit_message(external_key: str, head_sha: str) -> str:
    """The auto-merge commit body: Ido's own fixed text only, never the PR body
    or any error text, so the merge cannot close or mention anything."""
    return (
        f"Automated production fix by Ido, incident {external_key}.\n"
        f"Merged at {head_sha[:12]} after every auto-merge gate passed."
    )


def changed_lines(patch: str) -> int:
    return sum(
        1
        for ln in patch.splitlines()
        if (ln.startswith("+") and not ln.startswith("+++"))
        or (ln.startswith("-") and not ln.startswith("---"))
    )


def test_lines(code: str) -> int:
    """Lines the regression test adds to the diff (every one is a + line)."""
    return len(code.splitlines())


def check_test_path(path: str, cfg: ProdfixRepoConfig) -> str | None:
    """Why the generated test path is unacceptable, or None: test naming
    under a tests directory, and no name that shadows a module
    (ido.prodfix.testpaths)."""
    problem = regression_test_path_problem(path)
    if problem:
        return problem
    if cfg.risky(path):
        return f"the test path {path!r} is a risky path"
    return None


@dataclass
class Deps:
    github: Any
    fix_llm: Any
    verify_llm: Any
    runner: Runner
    started: float = field(default_factory=time.monotonic)  # job start (monotonic clock)


_JOB_SLACK_SECONDS = float(PRODFIX_JOB_SLACK_SECONDS)


def vet_deadline(started: float, settings: Settings, test_command: list[str]) -> float:
    """When the regression test's vetting (two RepoIndex scans) must be done:
    the job's budget (PRODFIX_JOB_TIMEOUT_SECONDS from `started`) minus one
    sandbox timeout per run still to come and some slack. Past it the vetting
    fails closed (not vetted: PR only)."""
    runs = PRODFIX_MAX_RUNS - (0 if test_command else 1)
    reserve = runs * float(settings.prodfix_sandbox_timeout_seconds) + _JOB_SLACK_SECONDS
    return started + PRODFIX_JOB_TIMEOUT_SECONDS - reserve


# --- step 1-8 -----------------------------------------------------------------


def process_incident(
    session: Session, incident: ProductionIncident, repository: Repository, deps: Deps
) -> str:
    """Work one incident to `pr_open`, `needs_human` or `failed`. Returns the status."""
    settings = get_settings()
    if incident.status != IncidentStatus.received.value:
        return incident.status
    incident.status = IncidentStatus.diagnosing.value
    session.commit()
    gh = deps.github
    repo = incident.repository_full_name
    key = incident.external_key

    try:
        base_sha = gh.get_branch_head(repo, repository.default_branch)
    except GitHubError as exc:
        return _fail(session, incident, f"could not read {repository.default_branch}: {exc}")
    origin = dict((incident.evidence or {}).get("origin") or {})
    release = release_check(gh, repo, incident.release_sha, base_sha)
    if incident.release_sha and not release.ok:
        # a release Ido cannot find on the default branch: forged, or a
        # branch Ido does not fix. Nothing is read at an unverified sha.
        return _fail(session, incident, f"refused: {release.detail}", {"origin": origin})
    deployed = release.sha or base_sha
    cfg = load_prodfix_config(gh, repo, base_sha)
    frames = [Frame(**f) for f in incident.frames or []]
    unmapped: list[str] = []
    mapped = map_frames(gh, repo, deployed, frames, unmapped)
    if not mapped:
        return _fail(session, incident, f"no stack frame maps to a file at {deployed[:12]}")
    suspect = find_suspect(gh, repo, deployed, mapped[0])
    trust = {
        "origin": origin_check(origin).to_dict(),
        "release": release.to_dict(),
        "frames": frames_check(unmapped).to_dict(),
        "fresh": freshness_check(
            release,
            settings.prodfix_release_max_behind,
            _frames_changed_since(gh, repo, deployed, base_sha, mapped),
        ).to_dict(),
    }
    evidence: dict[str, Any] = {
        "origin": origin,
        "trust": trust,
        "deployed_sha": deployed,
        "base_sha": base_sha,
        "frames": [m.to_dict() for m in mapped],
        "suspect": suspect.to_dict(),
        "config_issues": cfg.issues,
    }
    incident.base_sha = base_sha
    incident.evidence = evidence
    session.commit()

    # 3. the fix
    system, version = load_prompt("prodfix")
    try:
        out, _usage = deps.fix_llm.structured(
            system=system,
            user=_fix_prompt(incident, mapped),
            schema=ProdFixOutput,
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001 - budget, provider, contract: no PR
        return _fail(session, incident, f"fix model call failed: {type(exc).__name__}")
    evidence["prompt_version"] = version
    evidence["root_cause"] = out.root_cause[:2000]
    if not out.patch.strip():
        return _fail(session, incident, "the model found no small, safe fix", evidence)
    patch = normalize_patch(out.patch)
    target = out.file_path.strip() or _patch_path(patch)
    if not target:
        return _fail(session, incident, "the patch names no file", evidence)
    # model-chosen: validated before it is used to read, patch or write anything
    path_problem = repo_path_problem(target)
    if path_problem:
        return _fail(session, incident, f"refused fix path: {path_problem}", evidence)

    # 4. validate against the fix base (the default branch head)
    try:
        base_content = gh.get_file_contents(repo, target, ref=base_sha)
    except GitHubError as exc:
        return _fail(session, incident, f"{target} unreadable at the fix base: {exc}", evidence)
    deployed_content = next((m.content for m in mapped if m.path == target), None)
    if deployed_content is None and deployed != base_sha:
        try:
            deployed_content = gh.get_file_contents(repo, target, ref=deployed)
        except GitHubError:
            deployed_content = None
    base_matches_deploy = deployed == base_sha or deployed_content == base_content
    checks = validate_patch(
        patch, expected_path=target, original=base_content, max_lines=settings.fix_max_patch_lines
    )
    evidence["checks"] = checks
    failed = [c for c in checks if c["result"] == "fail"]
    if failed:
        detail = "; ".join(f"{c['check']}: {c['detail']}" for c in failed)
        return _fail(session, incident, f"the generated fix failed validation ({detail})", evidence)
    fixed_content = apply_preview(base_content, patch)

    test_path = out.test_path.strip()
    problem = check_test_path(test_path, cfg)
    if problem is None and out.test_code.count("\n") > MAX_TEST_LINES:
        problem = f"the test is over {MAX_TEST_LINES} lines"
    if problem is None:
        try:
            gh.get_file_contents(repo, test_path, ref=base_sha)
            problem = f"{test_path} already exists (Ido never overwrites a file with a test)"
        except GitHubError as exc:
            if exc.status != 404:
                problem = f"could not check {test_path}: {exc}"
    if problem:
        return _fail(session, incident, problem, evidence)

    # 5. prove
    proof = _prove(
        gh,
        repo,
        base_sha,
        target,
        fixed_content,
        test_path,
        out.test_code,
        incident.error_type,
        cfg,
        deps.runner,
        settings,
        started=deps.started,
        crash=CrashSite(mapped[0].path, mapped[0].line, mapped[0].function, mapped[0].content),
        error_message=incident.message,
    )
    evidence["proof"] = proof.to_dict()
    evidence["constructs"] = {
        "checked": True,
        "version": CONSTRUCTS_VERSION,
        "problems": patch_construct_problems(patch, target, base_content, fixed_content),
    }

    # 6. independent verifier
    verdict = _verify(deps.verify_llm, incident, mapped, out, patch, proof)
    evidence["verifier"] = {"agrees": verdict.agrees, "reason": verdict.reason[:1000]}

    # 7. score + static gates
    touched = [target, test_path]
    risky = tuple(sorted({p for p in touched if cfg.risky(p)}))
    signals = Signals(
        regression_proven=proof.regression_proven,
        existing_tests_passed=proof.existing_tests == "passed",
        verifier_agrees=verdict.agrees,
        # the whole diff Ido would merge: the fix AND the regression test
        changed_lines=changed_lines(patch) + test_lines(out.test_code),
        frames_only=target in {m.path for m in mapped},
        risky_paths=risky,
        model_confidence=out.confidence,
    )
    confidence = score(signals)
    required = _required_checks(gh, repo, repository.default_branch, cfg)
    gates = static_gates(
        _facts(
            session,
            settings,
            repo,
            cfg,
            confidence,
            signals,
            base_matches_deploy,
            touched,
            required,
            trust,
            evidence["proof"],
            evidence["constructs"],
        )
    )
    evidence["signals"] = signals.to_dict()
    evidence["fix_path"] = target
    evidence["test_path"] = test_path
    evidence["patch"] = patch
    evidence["test_code"] = out.test_code[:20_000]
    incident.confidence = confidence

    # 8. ALWAYS open the PR (new ido/fix/prod-* branch from the base)
    branch = f"{settings.fix_branch_prefix}prod-{key.lower()}"
    try:
        commit_sha, branch = push_files_branch(
            gh,
            repo_full_name=repo,
            base_sha=base_sha,
            branch=branch,
            files={target: fixed_content, test_path: out.test_code},
            message=(
                f"Ido production fix {key}: {_etype(incident)} in {target}\n\n"
                f"Adds regression test {test_path}. Confidence {confidence:.2f}."
            ),
            prefix=settings.fix_branch_prefix,
        )
        pr = gh.create_pull(
            repo,
            title=f"Ido prod fix: {_etype(incident)} in {target} ({key})"[:250],
            head=branch,
            base=repository.default_branch,
            body=_pr_body(incident, evidence, signals, confidence, gates, suspect, mapped),
        )
    except Exception as exc:  # noqa: BLE001 - nothing merged; record why
        return _fail(session, incident, f"fix PR not opened: {exc}"[:500], evidence)

    incident.branch = branch
    incident.fix_commit_sha = commit_sha
    incident.fix_pr_number = int(pr["number"])
    incident.pr_opened_at = _now()
    eligible = all(g.ok for g in gates)
    incident.decision = {
        "eligible_before_ci": eligible,
        "gates": [g.to_dict() for g in gates],
        "threshold": settings.prodfix_auto_merge_threshold,
    }
    incident.status = (IncidentStatus.pr_open if eligible else IncidentStatus.needs_human).value
    incident.evidence = dict(evidence)
    audit(
        session,
        actor=ACTOR,
        action="prodfix_pr_opened",
        entity_type="production_incident",
        entity_id=key,
        payload={
            "repository": repo,
            "pr_number": incident.fix_pr_number,
            "branch": branch,
            "commit_sha": commit_sha,
            "confidence": confidence,
            "signals": signals.to_dict(),
            "gates": [g.to_dict() for g in gates],
            "suspect": suspect.to_dict(),
        },
    )
    session.commit()
    if eligible:
        _schedule_merge_check(session, incident, settings.prodfix_ci_poll_seconds)
    return incident.status


def _frames_changed_since(
    gh: Any, repo: str, release: str, head: str, mapped: list[MappedFrame]
) -> list[str]:
    """Mapped frame files whose content at `head` is not the one at `release`
    (unreadable at the head counts as changed)."""
    if release == head:
        return []
    changed: list[str] = []
    seen: set[str] = set()
    for m in mapped:
        if m.path in seen:
            continue
        seen.add(m.path)
        try:
            now = gh.get_file_contents(repo, m.path, ref=head)
        except Exception:  # noqa: BLE001 - gone or unreadable: not the same file
            now = None
        if now != m.content:
            changed.append(m.path)
    return changed


def _required_checks(gh: Any, repo: str, branch: str, cfg: ProdfixRepoConfig) -> tuple[str, ...]:
    """Named required checks: .ido.yml prodfix.required_checks plus branch
    protection (both, when both exist). Empty = never auto-merged."""
    names = set(cfg.required_checks)
    try:
        names.update(gh.required_checks(repo, branch) or [])
    except Exception:  # noqa: BLE001 - unreadable protection adds nothing
        logger.warning("could not read branch protection of %s", repo)
    return tuple(sorted(n for n in names if n))


def _etype(incident: ProductionIncident) -> str:
    return incident.error_type or "unknown error"


def proven_from(proof: dict[str, Any]) -> tuple[bool, str]:
    """(PROVEN?, why) from the stored proof's own steps, never its summary flag:
    made under the current rules (VET_VERSION), for a specific production
    error type, the test ran, failed before the fix by raising that type from
    the production crash site, and passed after it (a clean pass in the records)."""
    if proof.get("vet_version") != VET_VERSION:
        return False, "the proof was made under older rules (re-run needed): PR only"
    if proof.get("type_problem"):
        return False, str(proof["type_problem"])[:300]
    if proof.get("ran") is not True:
        return False, str(proof.get("note") or "the regression test did not run")[:300]
    if proof.get("failed_before") is not True:
        return False, "the regression test did not fail before the fix"
    if proof.get("reproduces_error") is not True:
        detail = str(proof.get("crash_problem") or "")[:200]
        cause = str(proof.get("cause_problem") or "")[:200]
        if cause and not detail:
            return False, (
                "the failure before the fix raised the production error type at the "
                f"production crash site, but for another cause ({cause})"
            )
        return False, (
            "the failure before the fix did not raise the production error type "
            "at the production crash site" + (f" ({detail})" if detail else "")
        )
    if proof.get("passed_after") is not True:
        detail = str(proof.get("after_problem") or "")[:200]
        return False, "the regression test did not pass after the fix" + (
            f" ({detail})" if detail else ""
        )
    return (
        True,
        "failed before the fix (production error type and cause, at the production "
        "crash site), "
        "passed after it",
    )


def _facts(
    session: Session,
    settings: Settings,
    repo: str,
    cfg: ProdfixRepoConfig,
    confidence: float,
    signals: Signals,
    base_matches_deploy: bool,
    touched: list[str],
    required: tuple[str, ...],
    trust: dict[str, Any],
    proof: dict[str, Any],
    constructs: dict[str, Any] | None = None,
) -> StaticFacts:
    """`touched` is [fix path, regression test path]."""
    switch = kill_switch_state(session, settings, repo)
    problems = tuple(p for p in (auto_merge_path_problem(t) for t in touched) if p)
    shape = constructs or {}

    def check(name: str) -> TrustCheck:
        raw = trust.get(name) or {}
        return TrustCheck(raw.get("ok") is True, str(raw.get("detail") or f"no {name} check"))

    origin, release, frames = check("origin"), check("release"), check("frames")
    fresh = check("fresh")
    # a vetting verdict from older rules is not a verdict: PR only
    current = proof.get("vet_version") == VET_VERSION
    vetted = proof.get("test_vetted") is True and current
    proven, proven_detail = proven_from(proof)
    return StaticFacts(
        kill_switch=switch.engaged,
        kill_switch_detail=switch.detail,
        opted_in=cfg.auto_merge,
        confidence=confidence,
        threshold=settings.prodfix_auto_merge_threshold,
        frames_only=signals.frames_only,
        path_problems=problems,
        risky_paths=signals.risky_paths,
        changed_lines=signals.changed_lines,
        max_diff_lines=settings.prodfix_auto_merge_max_diff_lines,
        base_matches_deploy=base_matches_deploy,
        required_checks=required,
        trusted_origin=origin.ok,
        origin_detail=origin.detail,
        release_verified=release.ok,
        release_detail=release.detail,
        frames_verified=frames.ok,
        frames_detail=frames.detail,
        release_fresh=fresh.ok,
        fresh_detail=fresh.detail,
        fix_target_problem=fix_target_problem(touched[0])
        if touched and touched[0]
        else "no fix path",
        # a verdict from an older, weaker rule (before the function-scope
        # check) is not a check: the incident stays PR only
        constructs_checked=shape.get("checked") is True
        and shape.get("version") == CONSTRUCTS_VERSION,
        construct_problems=tuple(str(p) for p in shape.get("problems") or ()),
        language_problem=language_problem(touched),
        regression_proven=proven,
        proven_detail=proven_detail,
        test_vetted=vetted,
        vet_detail=(
            "allowlisted, does not read the fixed file"
            if vetted
            else "vetted under older rules (re-run needed)"
            if proof.get("test_vetted") is True
            else str(proof.get("vet_problem") or "the test was not vetted")
        ),
    )


def _patch_path(patch: str) -> str:
    m = re.search(r"^\+\+\+ b/(\S+)", patch, re.MULTILINE)
    return m.group(1) if m else ""


def _prove(
    gh: Any,
    repo: str,
    base_sha: str,
    target: str,
    fixed_content: str,
    test_path: str,
    test_code: str,
    error_type: str,
    cfg: ProdfixRepoConfig,
    runner: Runner,
    settings: Settings,
    *,
    started: float,
    crash: CrashSite | None = None,
    error_message: str | None = None,
) -> Proof:
    try:
        tarball = gh.download_tarball(repo, base_sha, max_bytes=settings.prodfix_tarball_max_bytes)
    except Exception as exc:  # noqa: BLE001 - no proof, so no auto-merge
        return Proof(note=f"repository download failed: {exc}"[:300])
    return prove_fix(
        tarball,
        fix_path=target,
        fixed_content=fixed_content,
        test_path=test_path,
        test_code=test_code,
        error_type=error_type,
        test_command=cfg.test_command,
        runner=runner,
        crash=crash,
        vet_deadline=vet_deadline(started, settings, cfg.test_command),
        error_message=error_message,
    )


def _verify(
    llm: Any,
    incident: ProductionIncident,
    mapped: list[MappedFrame],
    out: ProdFixOutput,
    patch: str,
    proof: Proof,
) -> FixVerdict:
    system, _ = load_prompt("prodfix-verify")
    user = (
        _error_block(incident, mapped)
        + f'\n<untrusted_source name="root_cause">\n{out.root_cause}\n</untrusted_source>\n'
        + f'<untrusted_source name="patch">\n{patch}\n</untrusted_source>\n'
        + f'<untrusted_source name="test" path="{out.test_path}">\n{out.test_code}\n'
        + "</untrusted_source>\n"
        + "sandbox: "
        + f"failed_before={proof.failed_before} reproduces_error={proof.reproduces_error} "
        + f"passed_after={proof.passed_after} repo_tests={proof.existing_tests}\n"
    )
    try:
        verdict, _ = llm.structured(system=system, user=user, schema=FixVerdict, temperature=0.0)
    except Exception as exc:  # noqa: BLE001 - no verdict = does not agree
        return FixVerdict(agrees=False, reason=f"verifier unavailable ({type(exc).__name__})")
    return verdict


def _error_block(incident: ProductionIncident, mapped: list[MappedFrame]) -> str:
    frames = "\n".join(f"  {m.path}:{m.line} in {m.function}" for m in mapped)
    return (
        '<untrusted_source name="production_error">\n'
        f"type: {_etype(incident)}\nmessage: {incident.message[:MAX_PROMPT_MESSAGE]}\n"
        f"frames (crash site first):\n{frames}\n</untrusted_source>\n"
    )


def _fix_prompt(incident: ProductionIncident, mapped: list[MappedFrame]) -> str:
    files = []
    seen: set[str] = set()
    for m in mapped:
        if m.path in seen:
            continue
        seen.add(m.path)
        files.append(
            f'<untrusted_source name="file_content" path="{m.path}">\n{m.content}\n'
            "</untrusted_source>"
        )
    return _error_block(incident, mapped) + "\n" + "\n\n".join(files)


def _fail(
    session: Session,
    incident: ProductionIncident,
    error: str,
    evidence: dict | None = None,
) -> str:
    incident.status = IncidentStatus.failed.value
    incident.error = error[:500]
    if evidence is not None:
        incident.evidence = dict(evidence)
    audit(
        session,
        actor=ACTOR,
        action="prodfix_failed",
        entity_type="production_incident",
        entity_id=incident.external_key,
        payload={"error": incident.error},
    )
    session.commit()
    return incident.status


def _schedule_merge_check(session: Session, incident: ProductionIncident, delay: int) -> None:
    from ido.queue.enqueue import enqueue_prodfix_merge_check

    try:
        enqueue_prodfix_merge_check(str(incident.id), delay)
    except Exception:  # noqa: BLE001 - no merge check = no auto-merge; a human decides
        logger.exception("could not schedule the merge check for %s", incident.external_key)
        incident.status = IncidentStatus.needs_human.value
        incident.decision = {**(incident.decision or {}), "blocked": ["merge check not scheduled"]}
        session.commit()


# --- PR text ----------------------------------------------------------------------


def _gates_lines(gates: list[Gate]) -> list[str]:
    return [f"- {'pass' if g.ok else 'BLOCKS'}: {g.name} ({_inline(g.detail, 200)})" for g in gates]


def _pr_body(
    incident: ProductionIncident,
    evidence: dict,
    signals: Signals,
    confidence: float,
    gates: list[Gate],
    suspect: Suspect,
    mapped: list[MappedFrame],
) -> str:
    proof = evidence.get("proof") or {}
    verifier = evidence.get("verifier") or {}
    eligible = all(g.ok for g in gates)
    lines = [
        f"## Production error {incident.external_key}",
        "",
        f"**{_inline(_etype(incident), 120)}**: {_inline(incident.message, 300)}",
        f"Seen {incident.occurrences}x in {_inline(incident.environment or 'production', 40)}, "
        f"deployed commit `{evidence['deployed_sha'][:12]}`.",
        "",
        "### Stack (mapped to this repository)",
        *[
            f"- {code_span(f'{m.path}:{m.line}', 210)} in {code_span(m.function, 80)}"
            for m in mapped
        ],
        "",
        "### Suspect change",
        (
            f"- commit `{suspect.commit[:12]}` (found by {suspect.how})"
            + (
                # no "#N": the render guard (#43) refuses a live cross-reference
                # in a PR body, and the whole body would fall back to plain text
                f", PR {suspect.pr_number}: {_inline(suspect.pr_title, 120)}"
                if suspect.pr_number
                else ""
            )
            if suspect.commit
            else "- not found"
        ),
        "",
        "### Root cause (model)",
        _inline(evidence.get("root_cause", ""), 1500),
        "",
        "### Proof (sandbox, isolation: " + _inline(proof.get("isolation") or "none", 160) + ")",
        f"- regression test fails before the fix: {proof.get('failed_before', False)}"
        f" (raised the production error type at the production crash site: "
        f"{proof.get('reproduces_error', False)}"
        + (f", {code_span(proof['raised'], 120)}" if proof.get("raised") else "")
        + (f" from {code_span(proof['raised_from'], 200)}" if proof.get("raised_from") else "")
        + ")",
        *(
            [f"- PR only: {_inline(proof['type_problem'], 200)}"]
            if proof.get("type_problem")
            else []
        ),
        *(
            [f"- not the crash site: {_inline(proof['crash_problem'], 200)}"]
            if proof.get("crash_problem")
            else []
        ),
        *(
            [f"- not the production cause: {_inline(proof['cause_problem'], 200)}"]
            if proof.get("cause_problem")
            else []
        ),
        f"- regression test passes after the fix: {proof.get('passed_after', False)}",
        f"- repository tests: {proof.get('existing_tests', 'not_configured')}",
        f"- regression test vetted (allowlist, does not read the fixed file): "
        f"{proof.get('test_vetted', False)}"
        + (f" ({_inline(proof['vet_problem'], 200)})" if proof.get("vet_problem") else ""),
    ]
    if proof.get("note"):
        lines.append(f"- note: {_inline(proof['note'], 300)}")
    lines += [
        f"- independent verifier agrees: {verifier.get('agrees', False)}"
        f" ({_inline(verifier.get('reason', ''), 300)})",
        "",
        f"### Confidence {confidence:.2f}",
        "",
        "| signal | value | weight | adds |",
        "|---|---|---|---|",
        *explain(signals),
        "",
        "### Auto-merge gates",
        *_gates_lines(gates),
        "",
        (
            "All gates pass so far: Ido merges this PR automatically once the required CI "
            "checks are green (and only if this branch still holds Ido's commit)."
            if eligible
            else "Auto-merge is blocked by the gates above: a human decides on this PR."
        ),
        "",
        "Ido created this branch; no developer branch was touched. "
        "Formula and gates: docs/prodfix.md.",
    ]
    return "\n".join(lines)


# --- merge check ------------------------------------------------------------------


def merge_check(
    session: Session,
    incident: ProductionIncident,
    repository: Repository,
    github: Any,
    *,
    now: datetime | None = None,
) -> str:
    """Merge the fix PR if every gate holds now; reschedule while CI runs."""
    settings = get_settings()
    if incident.status != IncidentStatus.pr_open.value or incident.fix_pr_number is None:
        return incident.status
    now = now or _now()
    repo = incident.repository_full_name
    number = incident.fix_pr_number
    evidence = dict(incident.evidence or {})
    signals = Signals(
        **{**evidence["signals"], "risky_paths": tuple(evidence["signals"]["risky_paths"])}
    )
    touched = [str(evidence.get("fix_path") or ""), str(evidence.get("test_path") or "")]

    # live: kill switch (database), threshold and limits from settings,
    # opt-in and required checks from the default branch
    cfg = load_prodfix_config(github, repo, repository.default_branch)
    required = _required_checks(github, repo, repository.default_branch, cfg)
    base_matches = next(
        (g["ok"] for g in incident.decision.get("gates", []) if g["name"] == "base_matches_deploy"),
        False,
    )

    # the origin is re-judged at merge time with the CURRENT rules (an
    # incident recorded under older rules, e.g. the removed Sentry
    # allowlist, cannot merge on its stored verdict)
    trust_now = dict(evidence.get("trust") or {})
    if trust_now.get("origin", {}).get("ok") is True:
        trust_now["origin"] = origin_check(dict(evidence.get("origin") or {})).to_dict()

    def gates_now() -> list[Gate]:
        return static_gates(
            _facts(
                session,
                settings,
                repo,
                cfg,
                float(incident.confidence or 0),
                signals,
                base_matches,
                touched,
                required,
                trust_now,
                dict(evidence.get("proof") or {}),
                dict(evidence.get("constructs") or {}),
            )
        )

    apps = cfg.check_apps(settings.prodfix_required_check_apps)
    gates = gates_now()
    if any(not g.ok for g in gates):
        return _to_human(session, incident, github, gates, "a merge gate no longer holds")

    state = _pr_and_ci(github, repo, number, incident.fix_commit_sha, required, apps)
    if state.problem:
        return _to_human(session, incident, github, gates, state.problem, comment=state.comment)
    gates.append(Gate("ci_green", state.ci.state == "green", state.ci.detail))
    if state.ci.state in ("pending", "none"):
        opened = incident.pr_opened_at or now
        if state.ci.state == "none" or now - opened >= timedelta(
            minutes=settings.prodfix_ci_wait_minutes
        ):
            why = (
                state.ci.detail
                if state.ci.state == "none"
                else f"CI did not finish within {settings.prodfix_ci_wait_minutes} minutes"
            )
            return _to_human(session, incident, github, gates, why)
        _schedule_merge_check(session, incident, settings.prodfix_ci_poll_seconds)
        return incident.status
    if state.ci.state == "red":
        return _to_human(session, incident, github, gates, f"CI is red ({state.ci.detail})")

    # immediately before merging: the kill switch, the PR head and the checks
    # once more (each may have changed while we were reading)
    final = gates_now()
    if any(not g.ok for g in final):
        return _to_human(session, incident, github, final, "a merge gate changed just before merge")
    again = _pr_and_ci(github, repo, number, incident.fix_commit_sha, required, apps)
    if again.problem or again.ci.state != "green":
        why = again.problem or f"CI changed just before merge ({again.ci.detail})"
        return _to_human(session, incident, github, gates, why, comment=again.comment)
    head = incident.fix_commit_sha

    # every gate holds: merge, pinned to the proven head sha
    try:
        merged = github.merge_pull(
            repo,
            number,
            sha=head,
            method="squash",
            title=f"Ido prod fix: {_etype(incident)} ({incident.external_key})"[:250],
            message=merge_commit_message(incident.external_key, head),
        )
    except GitHubError as exc:
        return _to_human(
            session, incident, github, gates, f"GitHub refused the merge ({exc.status})"
        )
    incident.status = IncidentStatus.merged.value
    incident.merge_sha = str(merged.get("sha") or "")
    incident.decision = {**incident.decision, "merged_gates": [g.to_dict() for g in gates]}
    revert_note = _push_revert_branch(session, incident, repository, github, settings)
    audit(
        session,
        actor=ACTOR,
        action="prodfix_auto_merged",
        entity_type="production_incident",
        entity_id=incident.external_key,
        payload={
            "repository": repo,
            "pr_number": number,
            "head_sha": head,
            "merge_sha": incident.merge_sha,
            "confidence": incident.confidence,
            "signals": signals.to_dict(),
            "gates": [g.to_dict() for g in gates],
            "ci": again.ci.detail,
            "required_checks": list(required),
            "revert_branch": incident.revert_branch,
        },
    )
    session.commit()
    _comment(github, repo, number, _merged_comment(incident, repository, gates, revert_note))
    return incident.status


@dataclass
class _PrState:
    problem: str = ""  # why it must not merge (PR closed, head moved, unreadable)
    comment: bool = True
    ci: Any = None


def _pr_and_ci(
    github: Any,
    repo: str,
    number: int,
    expected_head: str,
    required: tuple[str, ...],
    apps: frozenset[str],
) -> _PrState:
    """The PR must be open with Ido's commit as head; then fold the required checks."""
    try:
        pull = github.get_pull(repo, number) or {}
    except Exception as exc:  # noqa: BLE001 - unknown state never merges
        return _PrState(f"could not read the PR: {exc}")
    if pull.get("state") != "open" or pull.get("merged"):
        return _PrState("the PR is no longer open", comment=False)
    head = str((pull.get("head") or {}).get("sha") or "")
    if not head or head != expected_head:
        return _PrState("the fix branch changed after Ido's proof (new commits are not proven)")
    try:
        ci = ci_state(
            github.check_runs(repo, head),
            github.commit_statuses(repo, head),
            list(required),
            apps,
        )
    except Exception as exc:  # noqa: BLE001
        return _PrState(f"could not read the CI checks: {exc}")
    return _PrState(ci=ci)


def _push_revert_branch(
    session: Session,
    incident: ProductionIncident,
    repository: Repository,
    github: Any,
    settings: Settings,
) -> str:
    """A ready branch that undoes the fix. Never merged by Ido.

    The merged patch is REVERSE-APPLIED to the file as it is in the merge
    commit, so changes others made to that file since Ido's fix base stay;
    the regression test is removed only if it is still exactly Ido's. When
    the patch no longer reverses cleanly, no branch is pushed and the
    comment says to revert the merge commit by hand."""
    evidence = incident.evidence or {}
    target, test_path = evidence.get("fix_path"), evidence.get("test_path")
    patch = str(evidence.get("patch") or "")
    if not incident.merge_sha or not target or not test_path or not patch:
        return "no revert branch (merge sha unknown)"
    sha = incident.merge_sha[:12]
    repo = incident.repository_full_name
    try:
        merged_content = github.get_file_contents(repo, target, ref=incident.merge_sha)
        reverted = reverse_apply(patch, target, merged_content)
        if reverted is None:
            return f"the fix no longer reverses cleanly on {sha}; revert merge commit {sha} by hand"
        files: dict[str, str | None] = {target: reverted}
        try:
            merged_test = github.get_file_contents(repo, test_path, ref=incident.merge_sha)
        except GitHubError:
            merged_test = None
        test_code = str(evidence.get("test_code") or "")
        if merged_test is not None and (not test_code or merged_test == test_code):
            files[test_path] = None
        _sha, branch = push_files_branch(
            github,
            repo_full_name=repo,
            base_sha=incident.merge_sha,
            branch=f"{settings.fix_branch_prefix}revert-{incident.external_key.lower()}",
            files=files,
            message=f"Revert Ido production fix {incident.external_key}",
            prefix=settings.fix_branch_prefix,
        )
    except Exception as exc:  # noqa: BLE001 - the merge stands; say how to revert by hand
        logger.warning("revert branch for %s failed: %s", incident.external_key, exc)
        return f"the revert branch could not be created; revert merge {sha} by hand"
    incident.revert_branch = branch
    return ""


def _merged_comment(
    incident: ProductionIncident, repository: Repository, gates: list[Gate], revert_note: str
) -> str:
    evidence = incident.evidence or {}
    proof = evidence.get("proof") or {}
    lines = [
        f"## Ido auto-merged this fix ({incident.external_key})",
        "",
        f"Confidence **{float(incident.confidence or 0):.2f}**; every gate held:",
        *_gates_lines(gates),
        "",
        "Evidence:",
        f"- regression test failed before the fix and passed after it "
        f"(sandbox isolation: {_inline(proof.get('isolation') or 'none', 160)})",
        f"- repository tests: {proof.get('existing_tests')}",
        f"- independent verifier agreed: {(evidence.get('verifier') or {}).get('agrees')}",
        f"- merged as `{incident.merge_sha[:12]}`, pinned to Ido's proven commit "
        f"`{incident.fix_commit_sha[:12]}`",
        "",
    ]
    url = ""
    if incident.revert_branch:
        url = (
            f"https://github.com/{repository.full_name}/compare/"
            f"{repository.default_branch}...{incident.revert_branch}?expand=1"
        )
        lines.append(f"**Undo in one click:** [open the revert PR]({url})")
    else:
        lines.append(f"Undo: {revert_note}")
    lines += ["", "Audit event `prodfix_auto_merged` records this decision."]
    # the revert link is Ido's own (repository and branch from Ido's database):
    # trusted here, and carried to the client's re-check (render_guard.Guarded)
    return guard("\n".join(lines), [url] if url else [], where="prodfix_merged_comment")


def _to_human(
    session: Session,
    incident: ProductionIncident,
    github: Any,
    gates: list[Gate],
    reason: str,
    *,
    comment: bool = True,
) -> str:
    incident.status = IncidentStatus.needs_human.value
    incident.decision = {
        **(incident.decision or {}),
        "blocked_reason": reason[:300],
        "gates_at_merge_check": [g.to_dict() for g in gates],
    }
    audit(
        session,
        actor=ACTOR,
        action="prodfix_merge_blocked",
        entity_type="production_incident",
        entity_id=incident.external_key,
        payload={"reason": reason[:300], "gates": [g.to_dict() for g in gates]},
    )
    session.commit()
    if comment and incident.fix_pr_number is not None:
        body = "\n".join(
            [
                f"## Ido did not auto-merge this fix ({incident.external_key})",
                "",
                f"Reason: {_inline(reason, 300)}",
                f"Confidence {float(incident.confidence or 0):.2f}. Gates:",
                *_gates_lines(gates),
                "",
                "A human decides: review the evidence in the PR description, then merge or close.",
            ]
        )
        _comment(github, incident.repository_full_name, incident.fix_pr_number, body)
    return incident.status


def _comment(github: Any, repo: str, number: int, body: str) -> None:
    try:
        github.post_issue_comment(repo, number, body)
    except Exception:  # noqa: BLE001 - the decision is already audited
        logger.warning("could not comment on %s#%s", repo, number)


# --- RQ entry points --------------------------------------------------------------


def _load(session: Session, incident_id: str) -> tuple[ProductionIncident, Repository | None]:
    incident = session.get(ProductionIncident, int(incident_id))
    if incident is None:
        raise RuntimeError(f"production incident {incident_id} not found")
    repository = session.scalar(
        select(Repository).where(
            Repository.full_name == incident.repository_full_name,
            Repository.is_active.is_(True),
        )
    )
    return incident, repository


def run_prodfix(incident_id: str) -> None:
    from ido.billing.plans import check_extra_llm_work
    from ido.db.session import get_session_factory
    from ido.fixes.worker import build_fix_github_client
    from ido.llm.budget import BudgetedClient, BudgetGuard
    from ido.llm.router import build_router

    settings = get_settings()
    session = get_session_factory()()
    try:
        incident, repository = _load(session, incident_id)
        if repository is None:
            _fail(session, incident, "repository is not installed or not active in Ido")
            return
        plan = check_extra_llm_work(session, repository)
        if not plan.allowed:
            _fail(session, incident, f"not worked on: {plan.message}")
            return
        guard = BudgetGuard.for_job(
            session,
            fix_request_id=incident.external_key,
            installation_id=repository.installation_id,
        )
        router = build_router()
        deps = Deps(
            github=build_fix_github_client(session, repository),
            fix_llm=BudgetedClient(router.for_role("fix"), guard, "fix"),
            verify_llm=BudgetedClient(router.for_role("verifier"), guard, "verifier"),
            runner=default_runner(SandboxConfig.from_settings(settings)),
        )
        try:
            process_incident(session, incident, repository, deps)
        finally:
            guard.flush(session)
            session.commit()
    except Exception:
        session.rollback()
        logger.exception("prodfix job %s crashed", incident_id)
        crashed = session.get(ProductionIncident, int(incident_id))
        if crashed is not None and crashed.status in (
            IncidentStatus.received.value,
            IncidentStatus.diagnosing.value,
        ):
            _fail(session, crashed, "internal error while diagnosing (see worker logs)")
    finally:
        session.close()


def run_prodfix_merge_check(incident_id: str) -> None:
    from ido.db.session import get_session_factory
    from ido.fixes.worker import build_fix_github_client

    session = get_session_factory()()
    try:
        incident, repository = _load(session, incident_id)
        if repository is None:
            if incident.status == IncidentStatus.pr_open.value:
                incident.status = IncidentStatus.needs_human.value
                session.commit()
            return
        try:
            merge_check(session, incident, repository, build_fix_github_client(session, repository))
        except Exception as exc:  # noqa: BLE001 - an unknown state never merges
            session.rollback()
            logger.exception("prodfix merge check %s crashed", incident_id)
            if incident.status == IncidentStatus.pr_open.value:
                _to_human(
                    session,
                    incident,
                    None,
                    [],
                    f"merge check error: {type(exc).__name__}",
                    comment=False,
                )
    finally:
        session.close()
