"""A miniature Martian `offline/` tree for tests (no network, no real benchmark).

The stub steps keep Martian's interface (python -m code_review_benchmark.<step>
--tool X, cwd = workspace, MARTIAN_* env, results/<model>/*.json) so the harness'
orchestration, env and scoring paths run for real. Step 3 calls the gateway once
per PR, which proves MARTIAN_BASE_URL / MARTIAN_API_KEY reach the scripts.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from ido.bench.martian.dataset import BENCH_SOURCES

JUDGE = "anthropic/claude-opus-4-5-20251101"
JUDGE_DIR = "anthropic_claude-opus-4-5-20251101"

STEP_NOOP = "import sys\nprint('step ok', sys.argv[1:])\n"

STEP3 = r"""
import json, os, sys, time, urllib.request
from pathlib import Path
tool = sys.argv[sys.argv.index("--tool") + 1]
if os.environ.get("STUB_SLEEP"):
    time.sleep(float(os.environ["STUB_SLEEP"]))
model_dir = Path("results") / os.environ["MARTIAN_MODEL"].replace("/", "_")
model_dir.mkdir(parents=True, exist_ok=True)
data = json.loads(Path("results/benchmark_data.json").read_text())
ev_path = model_dir / "evaluations.json"
ev = json.loads(ev_path.read_text()) if ev_path.exists() else {}
for url, entry in data.items():
    req = urllib.request.Request(
        os.environ["MARTIAN_BASE_URL"] + "/chat/completions",
        data=json.dumps({"model": os.environ["MARTIAN_MODEL"], "messages": [
            {"role": "user", "content": "Golden Comment (the issue we're looking for):\n"
             + entry["golden_comments"][0]["comment"]
             + "\n\nCandidate Issue (from the tool's review):\n"
             + entry["reviews"][0]["review_comments"][0]["body"]
             + "\n\nInstructions:\n"}]}).encode(),
        headers={"Authorization": "Bearer " + os.environ["MARTIAN_API_KEY"],
                 "Content-Type": "application/json"})
    reply = json.loads(urllib.request.urlopen(req).read())
    answer = json.loads(reply["choices"][0]["message"]["content"])
    golden = entry["golden_comments"]
    hit = golden[:1] if answer["match"] else []
    tp = [dict(golden_comment=g["comment"], category=g["category"]) for g in hit]
    fn = [dict(golden_comment=g["comment"], category=g["category"]) for g in golden[len(tp):]]
    ev.setdefault(url, {})[tool] = {"tp": len(tp), "fp": 0 if tp else 1, "fn": len(fn),
        "true_positives": tp, "false_negatives": fn, "errors_count": 0,
        "leaked_ido_env": sorted(k for k in os.environ if k.startswith("IDO_"))}
ev_path.write_text(json.dumps(ev))
print("judged", len(data))
"""

SCORE_PROFILES = r"""
from pathlib import Path
PROFILE_CATEGORIES = {"core": frozenset({"bug", "security"})}
def _load_golden_categories(results_dir):
    return {}
def score_tools(evaluations, golden_categories, profile_name, beta):
    cats = PROFILE_CATEGORIES[profile_name]
    totals = {}
    for pr in evaluations.values():
        for tool, e in pr.items():
            t = totals.setdefault(tool, {"tp": 0, "fp": 0, "fn": 0, "prs": 0})
            t["tp"] += sum(1 for x in e.get("true_positives", []) if x.get("category") in cats)
            t["fn"] += sum(1 for x in e.get("false_negatives", []) if x.get("category") in cats)
            t["fp"] += e.get("fp", 0)
            t["prs"] += 1
    out = {}
    for tool, t in totals.items():
        p = t["tp"] / (t["tp"] + t["fp"]) if t["tp"] + t["fp"] else 0
        r = t["tp"] / (t["tp"] + t["fn"]) if t["tp"] + t["fn"] else 0
        f = 2 * p * r / (p + r) if p + r else 0.0
        out[tool] = dict(precision=p, recall=r, f1=f, fbeta=f, **t)
    return out
if __name__ == "__main__":
    print("score_profiles table")
"""


def pr_url(source: str, n: int) -> str:
    return f"https://github.com/example/{source}/pull/{n}"


def make_offline(root: Path, *, prs_per_source: int = 1) -> Path:
    offline = root / "offline"
    if offline.exists():
        return offline
    (offline / "golden_comments").mkdir(parents=True)
    bench: dict = {}
    published: dict = {}
    for source in BENCH_SOURCES:
        entries = []
        for n in range(1, prs_per_source + 1):
            url = pr_url(source, n)
            comments = [
                {
                    "comment": f"eval of user input in {source} handler is unsafe",
                    "severity": "High",
                    "category": "security",
                },
                {"comment": "typo in docstring", "severity": "Low", "category": "style"},
            ]
            entries.append({"pr_title": f"{source} PR {n}", "url": url, "comments": comments})
            bench[url] = {
                "pr_title": f"{source} PR {n}",
                "source_repo": source,
                "golden_comments": comments,
                "reviews": [{"tool": "other", "review_comments": []}],
            }
            published[url] = {
                "rival": {
                    "tp": 1,
                    "fp": 1,
                    "fn": 0,
                    "true_positives": [{"golden_comment": "x", "category": "security"}],
                    "false_negatives": [],
                },
                "ido": {"tp": 99, "fp": 0, "fn": 0, "true_positives": []},  # stale, must vanish
            }
        (offline / "golden_comments" / f"{source}.json").write_text(json.dumps(entries))
    (offline / "results" / JUDGE_DIR).mkdir(parents=True)
    (offline / "results" / "benchmark_data.json").write_text(json.dumps(bench))
    (offline / "results" / JUDGE_DIR / "evaluations.json").write_text(json.dumps(published))
    (offline / "results" / JUDGE_DIR / "candidates.json").write_text(json.dumps({}))
    code = offline / "code_review_benchmark"
    code.mkdir()
    (code / "__init__.py").write_text("")
    (code / "step2_extract_comments.py").write_text(STEP_NOOP)
    (code / "step2_5_dedup_candidates.py").write_text(STEP_NOOP)
    (code / "step3_judge_comments.py").write_text(STEP3)
    (offline / "analysis").mkdir()
    (offline / "analysis" / "score_profiles.py").write_text(SCORE_PROFILES)
    return offline


class FakeRunner:
    """Stands in for git/gh. gh api paths -> JSON; git commands are recorded;
    `git ls-tree` / `git cat-file blob` serve `blobs[(sha, path)]`."""

    def __init__(
        self,
        *,
        api: dict[str, object] | None = None,
        blobs: dict[tuple[str, str], str] | None = None,
        fail_base_fetch: bool = False,
        rev_parse: str = "",
        gitlinks: set[tuple[str, str]] | None = None,
        undecodable: set[tuple[str, str]] | None = None,
    ) -> None:
        self.gitlinks = gitlinks or set()
        self.blob_fetches: list[list[str]] = []
        self.undecodable = undecodable or set()
        self.api = api or {}
        self.blobs = blobs or {}
        self.fail_base_fetch = fail_base_fetch
        self.rev_parse = rev_parse
        self.calls: list[tuple[list[str], Path | None]] = []

    def __call__(self, argv: list[str], cwd: Path | None = None) -> str:
        self.calls.append((argv, cwd))
        if argv[0] == "gh":
            path = argv[-1]
            if path not in self.api:
                raise subprocess.CalledProcessError(1, argv)
            return json.dumps(self.api[path])
        sub = argv[1]
        if sub == "fetch" and self.fail_base_fetch and len(argv) > 8:
            raise subprocess.CalledProcessError(128, argv)
        if sub == "rev-parse":
            return self.rev_parse + "\n"
        if sub == "checkout" and cwd is not None:
            # emulate the sparse checkout of the pinned commit
            src = getattr(self, "offline_src", None)
            if src is not None:
                import shutil

                shutil.copytree(src, cwd / "offline")
            (cwd / ".git").mkdir(exist_ok=True)
        if sub == "ls-tree":
            sha = argv[3]
            rows = []
            for path in argv[5:]:
                if (sha, path) in self.blobs:
                    rows.append(f"100644 blob {sha}|{path}\t{path}")
                elif (sha, path) in self.gitlinks:
                    rows.append(f"160000 commit {'c' * 40}\t{path}")
            return "\0".join(rows) + ("\0" if rows else "")
        if sub == "-c":  # the batched blob fetch
            self.blob_fetches.append(argv[argv.index("origin") + 1 :])
            return ""
        if sub == "cat-file":
            sha, path = argv[3].split("|", 1)
            if argv[2] == "-s":
                return f"{len(self.blobs[(sha, path)].encode())}\n"
            if (sha, path) in self.undecodable:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "binary")
            return self.blobs[(sha, path)]
        return ""
