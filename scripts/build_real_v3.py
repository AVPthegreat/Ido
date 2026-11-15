"""Build eval/datasets/real_v3 (large, mixed real-world PRs, 7 languages).

    python scripts/build_real_v3.py mine  [--work /tmp/claude-1001/rv3]   # pick ranges, write sources.json
    python scripts/build_real_v3.py build [--work /tmp/claude-1001/rv3]   # sources.json -> cases/

Why: real_v2's buggy PRs are single reversed fixes (median ~9 changed lines, one
file), so "the changed hunk is the bug" and any reviewer that comments on every
hunk gets location credit. real_v3 hides the same kind of real bug inside a
realistic larger change.

Every buggy case is built from a real_v2 buggy case (a security-advisory fix or a
project-labelled bug-fix PR, fix commit F, its first parent P = the buggy code):

  head  = the real upstream tree at P (the bug is present), for the chosen files
  base  = the real upstream tree k first-parent commits earlier (A = P~k), with
          the fix F applied on top (a three-way `git merge-file A P F`)

so the PR (base -> head) is: k commits of real upstream development, applied
forward, PLUS the fix reversed. The bug's lines are real_v2's labels (AI-read and
narrowed), mapped line-for-line into the new excerpt. Files: the fix's file(s)
plus other non-test source files that the k commits changed, nearest directory
first, until the PR reaches a per-case target size drawn from 60-380 changed lines
(at least 3 files, at most 400 changed lines). A case is skipped when the fix does
not apply cleanly to A, or no k up to MAX_K gives a PR in range.

Clean cases are a forward range of real upstream commits from the same projects
(base = C~k, head = C, with C older than the buggy range), the fix's files left
out, the same size rules. "Clean" means no known bug, not proven bug-free.

Excerpts: a file of at most WHOLE_FILE lines is stored whole; a longer file keeps
CONTEXT lines around every change and replaces each longer unchanged run by ONE
marker comment line ("... N unchanged lines omitted ..."), identical in base and
head, so the diff is exact and line numbers are excerpt-relative.

Splits: a buggy case inherits the split of the real_v2 case it came from (so a
real_v2 held-out bug, never read while tuning, stays held out); clean cases are
`tuning` at positions 0 and 2 of every 5 (by case id), like real_v2.
Labels are `label_source: "ai"` until a person confirms them with the
human-labelling kit (scripts/real_v3_label_kit.py).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from ido.review.diffmodel import parse_files  # noqa: E402

OUT = ROOT / "eval" / "datasets" / "real_v3"
V2 = ROOT / "eval" / "datasets" / "real_v2"
DEPTH = 320  # first-parent history fetched per fix commit
MAX_K = 150  # most upstream commits folded into one buggy PR
K_STEPS = (2, 4, 7, 10, 15, 20, 30, 45, 65, 90, 120, 150)
MIN_LINES, MAX_LINES, MIN_FILES, MAX_FILES = 50, 400, 3, 12
TARGET_LO, TARGET_HI = 60, 380
MAX_PER_REPO = 2
BUGGY_PER_LANG = 30
CLEAN_PER_LANG = 10
WHOLE_FILE = 300
CONTEXT = 25
MAX_LINE_CHARS = 400  # longer lines mean minified or generated code
TUNING_POSITIONS = {0, 2}
CODE_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".java": "java",
    ".php": "php",
    ".rb": "ruby",
}
COMMENT_OF = {"python": "#", "ruby": "#"}  # everything else uses //
NOT_SOURCE = re.compile(
    r"(^|/)(tests?|__tests__|spec|specs|testdata|test-data|fixtures?|e2e|examples?|docs?|"
    r"vendor|third_party|node_modules|dist|build|benchmarks?|mocks?|generated)(/|$)"
    r"|_test\.go$|Tests?\.java$|IT\.java$|(^|/)test_[^/]*\.py$|_test\.py$|_spec\.rb$|_test\.rb$"
    r"|\.(test|spec|d)\.[cm]?[jt]sx?$|\.min\.js$|\.pb\.go$|_gen\.go$|\.generated\.|zz_generated"
    r"|(^|/)(conftest|setup)\.py$|(^|/)(static|assets|public|resources)/.*\.js$|vendor[-_.]",
    re.IGNORECASE,
)
SECRET = re.compile(
    r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{36}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9]{32,}|AIza[0-9A-Za-z_-]{35}"
)
# Only permissively licensed code goes in. GitHub's licence detection, plus these
# readings of the LICENSE file (15 Nov 2026) where GitHub says NOASSERTION/none.
PERMISSIVE = {
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "0BSD",
    "Unlicense",
    "Zlib",
    "BlueOak-1.0.0",
    "MulanPSL-2.0",
    "ZPL-2.1",
    "MIT-CMU",
    "Apache-2.0 OR GPL-2.0-or-later",
}
LICENSE_READ = {
    "benoitc/gunicorn": "MIT",
    "bytedeco/javacv": "Apache-2.0 OR GPL-2.0-or-later",
    "celery/celery": "BSD-3-Clause",
    "encode/django-rest-framework": "BSD-3-Clause",
    "gomarkdown/markdown": "BSD-2-Clause",
    "jetty/jetty.project": "EPL-2.0",
    "lodash/lodash": "MIT",
    "mantisbt/mantisbt": "unknown",
    "mozilla/bleach": "Apache-2.0",
    "oauth-xx/oauth-ruby": "MIT",
    "omnifaces/omnifaces": "Apache-2.0",
    "protocolbuffers/protobuf": "BSD-3-Clause",
    "python-pillow/Pillow": "MIT-CMU",
    "rack/rack": "MIT",
    "rack/rack-contrib": "MIT",
    "robo-code/robocode": "EPL-1.0",
    "rsantamaria/papercrop": "unknown",
    "ruby-concurrency/concurrent-ruby": "MIT",
    "sidekiq/sidekiq": "LGPL-3.0",
    "smarty-php/smarty": "LGPL-3.0",
    "socketio/socket.io-parser": "unknown",
    "twisted/twisted": "MIT",
    "verbb/formie": "Craft-License",
    "zopefoundation/RestrictedPython": "ZPL-2.1",
}

CATEGORY = {
    "security": "security",
    "logic": "correctness",
    "quality": "performance",
    "concurrency": "concurrency",
    "resource": "correctness",
    "error-handling": "correctness",
}


# ---------------------------------------------------------------- git helpers


def git(repo: Path, *args: str, check: bool = True, text: bool = True) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=False,
        timeout=900,
    )
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {str(out.stderr)[:300]}")
    return out.stdout


def ensure_commit(work: Path, repo: str, sha: str) -> Path:
    """A blobless, shallow clone that holds `sha` and DEPTH first-parent ancestors."""
    d = work / "repos" / repo.replace("/", "__")
    if not (d / ".git").is_dir():
        d.mkdir(parents=True, exist_ok=True)
        git(d, "init", "-q")
        git(d, "remote", "add", "origin", f"https://github.com/{repo}.git")
        git(d, "config", "advice.detachedHead", "false")
    mark = d / ".git" / f"ido-fetched-{sha}"
    if not mark.is_file():
        git(d, "fetch", "-q", "--filter=blob:none", f"--depth={DEPTH}", "origin", sha)
        mark.write_text("ok")
    return d


def show(repo: Path, sha: str, path: str) -> str | None:
    out = subprocess.run(
        ["git", "-C", str(repo), "show", f"{sha}:{path}"], capture_output=True, timeout=300
    )
    if out.returncode != 0:
        return None
    try:
        return out.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def rev(repo: Path, spec: str) -> str | None:
    out = git(repo, "rev-parse", "--verify", "-q", spec + "^{commit}", check=False).strip()
    return out or None


def changed_paths(repo: Path, a: str, b: str) -> dict[str, str]:
    """{path: status} between two commits (tree diff only, no blobs fetched)."""
    raw = git(repo, "diff", "--no-renames", "--name-status", "-z", a, b)
    parts = raw.split("\0")
    out = {}
    for i in range(0, len(parts) - 1, 2):
        out[parts[i + 1]] = parts[i]
    return out


def numstat(repo: Path, a: str, b: str, paths: list[str]) -> dict[str, int]:
    if not paths:
        return {}
    raw = git(repo, "diff", "--no-renames", "--numstat", a, b, "--", *paths)
    out = {}
    for line in raw.splitlines():
        add, dele, path = line.split("\t", 2)
        if add == "-":  # binary
            continue
        out[path] = int(add) + int(dele)
    return out


def merge_fix(base_a: str, head_p: str, fixed_f: str) -> str | None:
    """A with the fix (P -> F) applied: `git merge-file A P F`, None on conflict."""
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp/claude-1001") as tmp:
        t = Path(tmp)
        (t / "a").write_text(base_a, encoding="utf-8")
        (t / "p").write_text(head_p, encoding="utf-8")
        (t / "f").write_text(fixed_f, encoding="utf-8")
        r = subprocess.run(
            ["git", "merge-file", "-q", "-p", str(t / "a"), str(t / "p"), str(t / "f")],
            capture_output=True,
        )
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8")


def is_source(path: str) -> bool:
    ext = Path(path).suffix
    return ext in CODE_EXT and not NOT_SOURCE.search(path)


def license_of(repo: str, work: Path) -> str:
    if repo in LICENSE_READ:
        return LICENSE_READ[repo]
    target = work / "licenses" / repo.replace("/", "__")
    if target.is_file():
        return target.read_text().strip()
    out = (
        subprocess.run(
            ["gh", "api", f"repos/{repo}", "--jq", '.license.spdx_id // "unknown"'],
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout.strip()
        or "unknown"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(out)
    return out


# ---------------------------------------------------------------- hint scrubbing
#
# A reversed fix brings back the fix's own comments as deleted lines ("See
# GHSA-...", "security fix: ..."), and some code names its advisory. Those tell
# the reviewer where the bug is, so before excerpting: a comment-only line that
# names an advisory or reads like a security-fix note is removed, and an advisory
# id inside code is replaced. Labels are head-side, so head lines are remapped.

ADVISORY_ID = re.compile(r"\b(GHSA(?:-[0-9a-z]{4}){3}|CVE-\d{4}-\d{3,})\b", re.IGNORECASE)
HINT_WORDS = re.compile(
    r"GHSA-|CVE-\d|CWE-\d|vulnerab|security (fix|issue|bug|hole|problem|advisory|patch)"
    r"|security[- ]sensitive|\bexploit|\badvisory\b|\bsecurity:",
    re.IGNORECASE,
)
COMMENT_ONLY = re.compile(r"^\s*(#|//|/\*|\*|<!--|--)")


def scrub(text: str) -> tuple[str, dict[int, int | None]]:
    """(text without hint lines, {old 1-based line -> new line, None if removed})."""
    out: list[str] = []
    mapping: dict[int, int | None] = {}
    for i, line in enumerate(text.splitlines(keepends=True), start=1):
        if COMMENT_ONLY.match(line) and HINT_WORDS.search(line):
            mapping[i] = None
            continue
        out.append(ADVISORY_ID.sub("the issue", line))
        mapping[i] = len(out)
    return "".join(out), mapping


def remap_label(
    lo: int, hi: int, mapping: dict[int, int | None], head_lines: list[str]
) -> tuple[int, int, str | None]:
    """A full-file head label after scrubbing, with blank edge lines trimmed.
    Returns (lo, hi, note) where note says what was adjusted, if anything."""
    note = None
    new = [mapping.get(n) for n in range(lo, hi + 1)]
    kept = [n for n in new if n is not None]
    if not kept:  # the label was only a removed hint comment: use the next line
        after = [mapping[n] for n in sorted(mapping) if n > hi and mapping[n] is not None]
        if not after:
            raise ValueError("label covers only removed hint lines")
        kept = [after[0]]
        note = "moved off a removed hint comment"
    a, b = min(kept), max(kept)

    def blank(n: int) -> bool:
        return not head_lines[n - 1].strip()

    while a < b and blank(a):
        a += 1
    while b > a and blank(b):
        b -= 1
    if (a, b) != (min(kept), max(kept)):
        note = note or "blank edge lines trimmed"
    if blank(a):  # a label on one blank line: the nearest code line (before, then after)
        for d in (1, -1, 2, -2, 3, -3):
            m = a - d
            if 1 <= m <= len(head_lines) and not blank(m):
                a = b = m
                note = "moved from a blank line to the nearest code line"
                break
    return a, b, note


# ---------------------------------------------------------------- diffs, excerpts


def diff_lines(a: str, b: str) -> int:
    ops = difflib.SequenceMatcher(a=a.splitlines(), b=b.splitlines(), autojunk=False).get_opcodes()
    return sum((i2 - i1) + (j2 - j1) for t, i1, i2, j1, j2 in ops if t != "equal")


def excerpt(a_text: str, b_text: str, language: str) -> tuple[str, str, dict[int, int]]:
    """(base excerpt, head excerpt, {head full line -> head excerpt line}), 1-based."""
    a = a_text.splitlines(keepends=True)
    b = b_text.splitlines(keepends=True)
    for lines in (a, b):
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
    if max(len(a), len(b)) <= WHOLE_FILE:
        return "".join(a), "".join(b), {i: i for i in range(1, len(b) + 1)}
    cmt = COMMENT_OF.get(language, "//")
    ops = difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes()
    a_out: list[str] = []
    b_out: list[str] = []
    bmap: dict[int, int] = {}

    def keep(i1: int, i2: int, j1: int, j2: int) -> None:
        a_out.extend(a[i1:i2])
        for j in range(j1, j2):
            b_out.append(b[j])
            bmap[j + 1] = len(b_out)

    def marker(n: int) -> None:
        line = f"{cmt} ... {n} unchanged lines omitted ...\n"
        a_out.append(line)
        b_out.append(line)

    last = len(ops) - 1
    for idx, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag != "equal":
            keep(i1, i2, j1, j2)
            continue
        n = i2 - i1
        head_keep = CONTEXT if idx > 0 else 0
        tail_keep = CONTEXT if idx < last else 0
        if n <= head_keep + tail_keep + 8:
            keep(i1, i2, j1, j2)
            continue
        keep(i1, i1 + head_keep, j1, j1 + head_keep)
        marker(n - head_keep - tail_keep)
        keep(i2 - tail_keep, i2, j2 - tail_keep, j2)
    return "".join(a_out), "".join(b_out), bmap


def unified_patch(old: str, new: str) -> str:
    lines = list(
        difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), n=3)
    )
    body = lines[2:] if len(lines) >= 2 else []
    return "".join(ln if ln.endswith("\n") else ln + "\n" for ln in body)


def v2_labels_full(case: dict, p_text: str) -> list[dict] | None:
    """real_v2's labels (excerpt lines of P) as full-file lines of P."""
    p_lines = p_text.splitlines()
    out = []
    for loc in case["ground_truth"][0]["locations"]:
        ex = case["head_files"][loc["file_path"]].splitlines()
        offset = None
        for o in range(0, len(p_lines) - len(ex) + 1):
            if p_lines[o : o + len(ex)] == ex:
                offset = o
                break
        if offset is None:
            return None
        out.append(
            {
                "file": loc["file_path"],
                "lines": [loc["line_start"] + offset, loc["line_end"] + offset],
            }
        )
    return out


# ---------------------------------------------------------------- mining


def target_size(key: str) -> int:
    rnd = random.Random(int(hashlib.sha256(key.encode()).hexdigest()[:12], 16))
    # log-uniform over 60-380: as many small-ish as large PRs
    import math

    return round(math.exp(rnd.uniform(math.log(TARGET_LO), math.log(TARGET_HI))))


def _proximity(path: str, anchors: list[str]) -> int:
    best = 0
    for anchor in anchors:
        a = Path(anchor).parent.parts
        p = Path(path).parent.parts
        n = 0
        for x, y in zip(a, p, strict=False):
            if x != y:
                break
            n += 1
        best = max(best, n)
    return best


def select_files(
    fixed: dict[str, int], pool: dict[str, int], target: int
) -> tuple[list[str], int] | None:
    """Fix files first, then nearest other files, until target size and >= 3 files."""
    total = sum(fixed.values())
    if total > MAX_LINES:
        return None
    chosen = list(fixed)
    anchors = list(fixed)
    # nearest directory first, then the larger change (a PR is a few real edits,
    # not a sweep of one-line touches); never overshoot the target by more than 25%
    order = sorted(pool, key=lambda p: (-_proximity(p, anchors), -pool[p], p))
    ceiling = min(MAX_LINES, max(MIN_LINES, int(target * 1.25)))
    for path in order:
        if (total >= target and len(chosen) >= MIN_FILES) or len(chosen) >= MAX_FILES:
            break
        n = pool[path]
        if n == 0 or n > 250 or total + n > ceiling:
            continue
        chosen.append(path)
        total += n
    if len(chosen) >= MIN_FILES and total >= max(MIN_LINES, int(target * 0.8)):
        return chosen, total
    return None


def mine_buggy(case: dict, work: Path) -> dict | None:
    repo = case["source"]["repo"]
    fsha = case["source"]["commit_url"].rsplit("/", 1)[1]
    d = ensure_commit(work, repo, fsha)
    psha = rev(d, f"{fsha}^1")
    if psha is None:
        return {"skip": "no parent"}
    fix_files = list(case["head_files"])
    p_text = {f: show(d, psha, f) for f in fix_files}
    f_text = {f: show(d, fsha, f) for f in fix_files}
    if any(v is None for v in (*p_text.values(), *f_text.values())):
        return {"skip": "fix file unreadable"}
    labels = []
    for loc in case["ground_truth"][0]["locations"]:
        one = {"ground_truth": [{"locations": [loc]}], "head_files": case["head_files"]}
        got = v2_labels_full(one, p_text[loc["file_path"]] or "")
        if got is None:
            return {"skip": "v2 excerpt not found in P"}
        labels.extend(got)
    target = target_size(case["case_id"])
    for k in K_STEPS:
        asha = rev(d, f"{psha}~{k}")
        if asha is None:
            return {"skip": f"history shorter than {k}"}
        base_fix = {}
        for f in fix_files:
            a_text = show(d, asha, f)
            if a_text is None:
                return {"skip": "fix file missing at A"}
            merged = merge_fix(a_text, p_text[f] or "", f_text[f] or "")
            if merged is None:
                break
            base_fix[f] = merged
        if len(base_fix) < len(fix_files):
            return {"skip": f"fix does not apply at P~{k}"}
        fixed = {f: diff_lines(base_fix[f], p_text[f] or "") for f in fix_files}
        changed = changed_paths(d, asha, psha)
        cands = [
            p for p, st in changed.items() if st in ("M", "A") and is_source(p) and p not in fixed
        ]
        if len(cands) < MIN_FILES - len(fixed):
            continue
        if len(cands) > 400:
            cands = sorted(cands, key=lambda p: -_proximity(p, fix_files))[:400]
        pool = numstat(d, asha, psha, cands)
        picked = select_files(fixed, pool, target)
        if picked is None:
            if sum(fixed.values()) > MAX_LINES:
                return {"skip": "fix files alone too large"}
            continue
        files, total = picked
        commits = int(git(d, "rev-list", "--count", "--first-parent", f"{asha}..{psha}").strip())
        return {
            "kind": case["group"],
            "from_v2": case["case_id"],
            "split": case["split"],
            "language": case["language"],
            "repo": repo,
            "fix": fsha,
            "head": psha,
            "range_base": asha,
            "k": k,
            "commits": commits,
            "target": target,
            "changed_lines": total,
            "fix_files": fix_files,
            "files": files,
            "labels": labels,
            "why": case["ground_truth"][0]["why"],
            "bug_type": case["bug_type"],
            "cwe": case["ground_truth"][0].get("cwe"),
            "advisory": case["source"].get("advisory"),
            "cve": case["source"].get("cve"),
            "bugfix_pr": case["source"].get("bugfix_pr"),
        }
    return {"skip": f"no range up to P~{K_STEPS[-1]} reaches the size"}


def mine_clean(src: dict, work: Path, key: str) -> dict | None:
    repo = src["repo"]
    d = ensure_commit(work, repo, src["fix"])
    target = target_size("clean:" + key)
    tip = rev(d, f"{src['range_base']}~1")
    if tip is None:
        return None
    for k in K_STEPS:
        lo = rev(d, f"{tip}~{k}")
        if lo is None:
            return None
        changed = changed_paths(d, lo, tip)
        cands = [
            p
            for p, st in changed.items()
            if st in ("M", "A") and is_source(p) and p not in src["fix_files"]
        ]
        if len(cands) < MIN_FILES:
            continue
        if len(cands) > 400:
            cands = sorted(cands)[:400]
        pool = numstat(d, lo, tip, cands)
        # anchor on the most-changed file so the PR clusters in one area
        anchor = max(pool, key=lambda p: (pool[p] if pool[p] <= 200 else -1, p), default=None)
        if anchor is None or pool[anchor] > 200:
            continue
        rest = {p: n for p, n in pool.items() if p != anchor}
        picked = select_files({anchor: pool[anchor]}, rest, target)
        if picked is None:
            continue
        files, total = picked
        commits = int(git(d, "rev-list", "--count", "--first-parent", f"{lo}..{tip}").strip())
        return {
            "kind": "clean",
            "language": src["language"],
            "repo": repo,
            "head": tip,
            "range_base": lo,
            "k": k,
            "commits": commits,
            "target": target,
            "changed_lines": total,
            "files": files,
        }
    return None


def cmd_mine(work: Path, workers: int) -> None:
    cases = [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted((V2 / "cases").glob("*.json"))
    ]
    buggy = [c for c in cases if c["ground_truth"]]
    log = work / "mine.jsonl"
    done: dict[str, dict] = {}
    if log.is_file():
        for line in log.read_text().splitlines():
            row = json.loads(line)
            done[row["key"]] = row["result"]

    def one_repo(group: list[dict]) -> list[tuple[str, dict]]:
        # one worker per repository (git dirs are not shared between threads);
        # stop once the repository has given MAX_PER_REPO cases
        out = []
        ok = 0
        for case in group:
            key = case["case_id"]
            if key in done:
                res = done[key]
            elif ok >= MAX_PER_REPO:
                continue
            else:
                try:
                    res = mine_buggy(case, work) or {"skip": "none"}
                except Exception as exc:  # noqa: BLE001 - a failed candidate is a skip
                    res = {"skip": f"{type(exc).__name__}: {str(exc)[:200]}"}
                with log.open("a") as fh:
                    fh.write(json.dumps({"key": key, "result": res}) + "\n")
            ok += "skip" not in res
            out.append((key, res))
        return out

    by_repo: dict[str, list[dict]] = defaultdict(list)
    for c in buggy:
        by_repo[c["source"]["repo"]].append(c)
    with ThreadPoolExecutor(workers) as pool:
        results = {k: r for chunk in pool.map(one_repo, by_repo.values()) for k, r in chunk}
    reasons = Counter(r.get("skip", "ok").split(":")[0] for r in results.values())
    print("buggy candidates:", dict(reasons), file=sys.stderr)

    picked: list[dict] = []
    per_repo: dict[str, int] = defaultdict(int)
    for key in sorted(results):
        r = results[key]
        if "skip" in r or per_repo[r["repo"]] >= MAX_PER_REPO:
            continue
        per_repo[r["repo"]] += 1
        picked.append(r)
    # at most BUGGY_PER_LANG per language (Go alone gives more than the rest), a
    # seeded draw so the choice does not depend on case names
    by_lang: dict[str, list[dict]] = defaultdict(list)
    for r in picked:
        by_lang[r["language"]].append(r)
    picked = []
    for lang, rows in sorted(by_lang.items()):
        random.Random(f"real_v3:{lang}").shuffle(rows)
        picked.extend(rows[:BUGGY_PER_LANG])

    # clean: one per repo that gave a buggy case, round-robin over languages
    clean_log = work / "mine_clean.jsonl"
    cdone: dict[str, dict] = {}
    if clean_log.is_file():
        for line in clean_log.read_text().splitlines():
            row = json.loads(line)
            cdone[row["key"]] = row["result"]
    first_of_repo: dict[str, dict] = {}
    for r in picked:
        first_of_repo.setdefault(r["repo"], r)

    def clean_one(src: dict) -> tuple[str, dict]:
        key = src["repo"]
        if key in cdone:
            return key, cdone[key]
        try:
            res = mine_clean(src, work, key) or {"skip": "none"}
        except Exception as exc:  # noqa: BLE001
            res = {"skip": f"{type(exc).__name__}: {str(exc)[:200]}"}
        with clean_log.open("a") as fh:
            fh.write(json.dumps({"key": key, "result": res}) + "\n")
        return key, res

    with ThreadPoolExecutor(workers) as pool:
        cleans = dict(pool.map(clean_one, first_of_repo.values()))
    clean_by_lang: dict[str, list[dict]] = defaultdict(list)
    for c in sorted((c for c in cleans.values() if "skip" not in c), key=lambda c: c["repo"]):
        clean_by_lang[c["language"]].append(c)
    ok_clean = []
    for lang, rows in sorted(clean_by_lang.items()):
        random.Random(f"real_v3:clean:{lang}").shuffle(rows)
        ok_clean.extend(rows[:CLEAN_PER_LANG])
    sources = sorted(picked, key=lambda r: (r["language"], r["from_v2"])) + sorted(
        ok_clean, key=lambda r: (r["language"], r["repo"])
    )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sources.json").write_text(json.dumps(sources, indent=1) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "buggy": len(picked),
                "clean": len(ok_clean),
                "by_language": Counter(s["language"] for s in sources),
            },
            default=dict,
        )
    )


# ---------------------------------------------------------------- build


def project_of(repo: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", repo.split("/")[1].lower())


def build_case(src: dict, work: Path) -> dict:
    repo = src["repo"]
    d = ensure_commit(work, repo, src.get("fix") or src["head"])
    buggy = src["kind"] != "clean"
    language = src["language"]
    base_files: dict[str, str] = {}
    head_files: dict[str, str] = {}
    files = []
    bmaps: dict[str, dict[int, int]] = {}
    hmaps: dict[str, dict[int, int | None]] = {}
    heads: dict[str, list[str]] = {}
    for path in src["files"]:
        head = show(d, src["head"], path)
        base = show(d, src["range_base"], path)
        if head is None:
            raise ValueError(f"{path} missing at head")
        status = "added" if base is None else "modified"
        base = base or ""
        if buggy and path in src["fix_files"]:
            fixed = show(d, src["fix"], path)
            merged = merge_fix(base, head, fixed or "")
            if merged is None:
                raise ValueError(f"fix no longer applies to {path}")
            base = merged
        is_fix = buggy and path in src["fix_files"]
        longest = max((len(ln) for ln in (head + "\n" + base).splitlines()), default=0)
        # a fix file is real_v2's own case file: only clearly minified code is refused
        if (not is_fix and NOT_SOURCE.search(path)) or longest > MAX_LINE_CHARS * (
            5 if is_fix else 1
        ):
            if is_fix:
                raise ValueError(f"{path} looks minified or generated")
            continue  # leave a minified/vendored/generated file out of the PR
        if SECRET.search(head) or SECRET.search(base):
            raise ValueError(f"{path} matches a secret pattern")
        base, _ = scrub(base)
        head, hmap = scrub(head)
        hmaps[path] = hmap
        heads[path] = head.splitlines()
        lang = CODE_EXT.get(Path(path).suffix, language)
        a_ex, b_ex, bmap = excerpt(base, head, lang)
        bmaps[path] = bmap
        base_files[path] = a_ex
        head_files[path] = b_ex
        patch = unified_patch(a_ex, b_ex)
        if not patch:
            if is_fix:
                raise ValueError(f"{path}: no change")
            continue
        files.append(
            {
                "filename": path,
                "status": status,
                "additions": sum(
                    1
                    for ln in patch.splitlines()
                    if ln.startswith("+") and not ln.startswith("+++")
                ),
                "deletions": sum(
                    1
                    for ln in patch.splitlines()
                    if ln.startswith("-") and not ln.startswith("---")
                ),
                "patch": patch,
            }
        )
    for f in files:
        if f["status"] == "added":
            base_files.pop(f["filename"], None)
    changed = sum(f["additions"] + f["deletions"] for f in files)
    if not (MIN_LINES <= changed <= MAX_LINES) or len(files) < MIN_FILES:
        raise ValueError(f"size out of range: {changed} lines, {len(files)} files")
    ground_truth = []
    if buggy:
        parsed = {fd.new_path: fd for fd in parse_files(files)}
        locations = []
        notes = []
        for lab in src["labels"]:
            lo, hi, note = remap_label(*lab["lines"], hmaps[lab["file"]], heads[lab["file"]])
            if note:
                notes.append(note)
            m = bmaps[lab["file"]]
            if lo not in m or hi not in m:
                raise ValueError(f"label {lab} falls in an omitted region")
            loc = {"file_path": lab["file"], "line_start": m[lo], "line_end": m[hi]}
            if not parsed[lab["file"]].is_new_side_range(loc["line_start"], loc["line_end"]):
                raise ValueError(f"label {loc} is outside the diff")
            locations.append(loc)
        ground_truth.append(
            {
                **locations[0],
                "locations": locations,
                "category": CATEGORY[src["kind"]],
                "severity": "high" if src["kind"] == "security" else "medium",
                "bug_type": src["bug_type"],
                "cwe": src.get("cwe"),
                "why": src["why"],
                "label_source": "ai",
                **({"label_adjusted": sorted(set(notes))} if notes else {}),
            }
        )
    # file order must not point at the bug: a seeded shuffle (the fix file was
    # first by construction), and a title that names no file
    rnd = random.Random(f"real_v3:order:{repo}:{src['head']}")
    rnd.shuffle(files)
    order = [f["filename"] for f in files]
    base_files = {p: base_files[p] for p in order if p in base_files}
    head_files = {p: head_files[p] for p in order}
    title = f"Update {len(files)} files"
    return {
        "files": files,
        "base_files": base_files,
        "head_files": head_files,
        "ground_truth": ground_truth,
        "pr_title": title,
        "changed_lines": changed,
    }


LICENSE_FILE = re.compile(
    r"^(LICEN[CS]E|COPYING|NOTICE|COPYRIGHT|AUTHORS)([-_.][A-Za-z0-9.-]+)?$", re.IGNORECASE
)


def store_license_texts(repo: str, sha: str, work: Path) -> list[str]:
    """Copy the project's LICENSE / NOTICE / COPYING files, as they are at `sha`
    (the case's head commit), to licenses/<owner>__<repo>/. Returns their paths
    relative to the dataset. Falls back to GitHub's licence endpoint (default
    branch) when the top level has none."""
    d = work / "repos" / repo.replace("/", "__")
    dest = OUT / "licenses" / repo.replace("/", "__")
    names = [
        n
        for n in git(d, "ls-tree", "--name-only", sha).splitlines()
        if LICENSE_FILE.match(n) and not n.upper().startswith("AUTHORS")
    ]
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for name in sorted(names):
        text = show(d, sha, name)
        if text is None:
            continue
        (dest / name).write_text(text, encoding="utf-8")
        out.append(f"licenses/{dest.name}/{name}")
    if not out:
        import base64

        raw = subprocess.run(
            ["gh", "api", f"repos/{repo}/license", "--jq", ".content"],
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout.strip()
        if raw:
            (dest / "LICENSE").write_text(base64.b64decode(raw).decode("utf-8"), encoding="utf-8")
            (dest / "SOURCE.txt").write_text(
                f"LICENSE fetched from https://github.com/{repo} (default branch): "
                f"the top level at {sha} has no licence file.\n",
                encoding="utf-8",
            )
            out = [f"licenses/{dest.name}/LICENSE", f"licenses/{dest.name}/SOURCE.txt"]
    if not out:
        raise ValueError(f"{repo}: no licence text found")
    return out


def provenance(src: dict, lic: str) -> str:
    rng = f"https://github.com/{src['repo']}/compare/{src['range_base'][:12]}...{src['head'][:12]}"
    if src["kind"] == "clean":
        return (
            f"real-world: {rng} ({src['commits']} upstream commits, forward), no known bug; "
            f"license {lic}; excerpt"
        )
    ref = (
        f"{src['advisory']}" + (f", {src['cve']}" if src.get("cve") else "")
        if src.get("advisory")
        else f"bug-fix PR {src.get('bugfix_pr')}"
    )
    return (
        f"real-world: {rng} ({src['commits']} upstream commits, forward) plus the fix "
        f"https://github.com/{src['repo']}/commit/{src['fix']} ({ref}) reversed; "
        f"from real_v2 case {src['from_v2']}; license {lic}; excerpt"
    )


def size_bucket(n: int) -> str:
    return "50-99" if n < 100 else ("100-199" if n < 200 else "200-400")


def cmd_build(work: Path) -> None:
    sources = json.loads((OUT / "sources.json").read_text(encoding="utf-8"))
    built = []
    for src in sources:
        if src.get("drop"):
            continue
        lic = license_of(src["repo"], work)
        if lic not in PERMISSIVE:
            print(
                f"skip {src['repo']} {src.get('from_v2', 'clean')}: licence {lic}", file=sys.stderr
            )
            continue
        try:
            entry = build_case(src, work)
        except (ValueError, RuntimeError) as exc:
            print(f"skip {src['repo']} {src.get('from_v2', 'clean')}: {exc}", file=sys.stderr)
            continue
        built.append((src, entry))
    lic_dir = OUT / "licenses"
    if lic_dir.exists():
        shutil.rmtree(lic_dir)
    lic_files: dict[str, list[str]] = {}
    lic_commit: dict[str, str] = {}
    for src, _ in sorted(built, key=lambda t: (t[0]["repo"], t[0]["head"])):
        if src["repo"] not in lic_files:
            lic_commit[src["repo"]] = src["head"]
            lic_files[src["repo"]] = store_license_texts(src["repo"], src["head"], work)
    used: dict[str, int] = defaultdict(int)
    cases = []
    for src, entry in sorted(built, key=lambda t: (t[0]["repo"], t[0]["head"])):
        project = project_of(src["repo"])
        used[project] += 1
        cid = f"{project}_l{used[project]:02d}"
        lic = license_of(src["repo"], work)
        buggy = src["kind"] != "clean"
        cases.append(
            {
                "case_id": cid,
                "group": src["kind"] if buggy else "clean",
                "split": src.get("split", ""),
                "bug_type": src["bug_type"] if buggy else "clean",
                "language": src["language"],
                "size": size_bucket(entry["changed_lines"]),
                "changed_lines": entry["changed_lines"],
                "provenance": provenance(src, lic),
                "source": {
                    "repo": src["repo"],
                    "license": lic,
                    "license_files": lic_files[src["repo"]],
                    "license_files_commit": lic_commit[src["repo"]],
                    "kind": "embedded-reversed-fix" if buggy else "clean-range",
                    "range_base": src["range_base"],
                    "head": src["head"],
                    "commits": src["commits"],
                    "compare_url": (
                        f"https://github.com/{src['repo']}/compare/"
                        f"{src['range_base']}...{src['head']}"
                    ),
                    **(
                        {
                            "fix_commit_url": f"https://github.com/{src['repo']}/commit/{src['fix']}",
                            "advisory": src.get("advisory"),
                            "cve": src.get("cve"),
                            "bugfix_pr": src.get("bugfix_pr"),
                            "from_real_v2": src["from_v2"],
                        }
                        if buggy
                        else {}
                    ),
                },
                "label_source": "ai" if buggy else None,
                "pr_title": entry["pr_title"],
                "pr_description": "",
                "base_files": entry["base_files"],
                "head_files": entry["head_files"],
                "files": entry["files"],
                "ground_truth": entry["ground_truth"],
            }
        )
    pos: dict[str, int] = defaultdict(int)
    for c in sorted(cases, key=lambda c: c["case_id"]):
        if c["group"] == "clean":
            p = pos[c["language"]] % 5
            pos[c["language"]] += 1
            c["split"] = "tuning" if p in TUNING_POSITIONS else "heldout"
    cases_dir = OUT / "cases"
    if cases_dir.exists():
        shutil.rmtree(cases_dir)
    cases_dir.mkdir(parents=True)
    for c in cases:
        (cases_dir / f"{c['case_id']}.json").write_text(
            json.dumps(c, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    # a person's answers (scripts/real_v3_label_kit.py) survive a rebuild
    labels = OUT / "human_labels.json"
    if labels.is_file():
        import real_v3_label_kit as kit

        kit.apply_labels(cases_dir, json.loads(labels.read_text(encoding="utf-8")))
        cases = [
            json.loads(p.read_text(encoding="utf-8")) for p in sorted(cases_dir.glob("*.json"))
        ]
    write_manifest(cases)
    write_sources_md(cases)


def cmd_manifest() -> None:
    """Rewrite manifest.json from the case files (no network), e.g. after an import."""
    cases = [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted((OUT / "cases").glob("*.json"))
    ]
    write_manifest(cases)


def write_manifest(cases: list[dict]) -> None:
    def count(fn) -> dict:  # type: ignore[no-untyped-def]
        return dict(sorted(Counter(fn(c) for c in cases).items()))

    lines = sorted(c["changed_lines"] for c in cases)
    files = sorted(len(c["files"]) for c in cases)
    manifest = {
        "dataset": "real_v3",
        "cases": len(cases),
        "bugs": sum(len(c["ground_truth"]) for c in cases),
        "clean": sum(1 for c in cases if not c["ground_truth"]),
        "changed_lines": {"min": lines[0], "median": lines[len(lines) // 2], "max": lines[-1]},
        "files_per_case": {"min": files[0], "median": files[len(files) // 2], "max": files[-1]},
        "label_source": count(lambda c: c.get("label_source") or "clean"),
        "excluded_by_human": sorted(c["case_id"] for c in cases if c.get("exclude")),
        "splits": {
            s: sorted(c["case_id"] for c in cases if c["split"] == s) for s in ("tuning", "heldout")
        },
        "groups": count(lambda c: c["group"]),
        "languages": count(lambda c: c["language"]),
        "language_x_kind": count(
            lambda c: f"{c['language']}/{'buggy' if c['ground_truth'] else 'clean'}"
        ),
        "sizes": count(lambda c: c["size"]),
        "split_x_kind": count(
            lambda c: f"{c['split']}/{'buggy' if c['ground_truth'] else 'clean'}"
        ),
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in manifest.items() if k != "splits"}))


def write_sources_md(cases: list[dict]) -> None:
    rows = [
        "# real_v3 sources",
        "",
        "Every case, where it comes from and under which licence. A buggy case is a range of real",
        "upstream commits applied forward plus a real fix reversed (the bug of the real_v2 case named);",
        "a clean case is a range of real upstream commits only. Generated by",
        "`scripts/build_real_v3.py`; do not edit by hand.",
        "",
        "| case | split | group | language | changed lines / files | repo (licence) | upstream range | fix (advisory or bug-fix PR) | from real_v2 | what the bug is |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in sorted(cases, key=lambda c: (c["group"] == "clean", c["language"], c["case_id"])):
        s = c["source"]
        rng = f"[{s['range_base'][:8]}...{s['head'][:8]}]({s['compare_url']}) ({s['commits']} commits)"
        if c["ground_truth"]:
            sha = s["fix_commit_url"].rsplit("/", 1)[1][:10]
            ref = (
                f"[{s['advisory']}](https://github.com/advisories/{s['advisory']})"
                if s.get("advisory")
                else (f"[PR]({s['bugfix_pr']})" if s.get("bugfix_pr") else "-")
            )
            fix = f"[{sha}]({s['fix_commit_url']}) {ref}"
            what = c["ground_truth"][0]["why"].replace("|", "\\|")
            v2 = s["from_real_v2"]
        else:
            fix, what, v2 = "-", "no known bug", "-"
        rows.append(
            f"| {c['case_id']} | {c['split']} | {c['group']} | {c['language']} | "
            f"{c['changed_lines']} / {len(c['files'])} | {s['repo']} ({s['license']}) | {rng} | "
            f"{fix} | {v2} | {what} |"
        )
    (OUT / "SOURCES.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["mine", "build", "manifest"])
    ap.add_argument("--work", default="/tmp/claude-1001/rv3")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if args.action == "mine":
        cmd_mine(work, args.workers)
    elif args.action == "manifest":
        cmd_manifest()
    else:
        cmd_build(work)


if __name__ == "__main__":
    main()
