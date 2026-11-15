"""Pilot: does repository context beyond the diff help on real PRs?

The real_v2 cases are excerpts with no repository around them, so repository
context cannot be measured on them directly. Each case records its upstream
project and commit, so for a sample of held-out cases this script rebuilds
the repository as it was at the case's head (a reversed fix: the fix commit's
first parent; a clean commit: the commit itself) from public GitHub, keeps
only source files of the supported languages, and serves them through a fake
GitHub client. The diff file itself is still served from the case excerpt,
so every anchor and label stays exactly as in the dataset.

    python scripts/repo_context_pilot.py select --n 50          # sample ids (no labels read)
    python scripts/repo_context_pilot.py fetch                  # trees -> --work dir
    python scripts/repo_context_pilot.py run --context on|off   # one config, real LLM
    python scripts/repo_context_pilot.py compare OFF.json ON.json

Selection is a seeded random sample of held-out case ids whose upstream
commit is a full sha; it never reads labels. Code search is emulated by a
word grep over the head tree (GitHub's real search covers the default
branch, which is close to but not the same as the PR head).
"""

from __future__ import annotations

import argparse
import io
import json
import random
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "eval" / "datasets" / "real_v2"
DEFAULT_WORK = Path("/tmp/claude-1001/ido-repo-context-pilot")
SEED = 20261115
MAX_TAR_BYTES = 250_000_000
MAX_FILE_BYTES = 400_000


def _cases() -> dict[str, dict]:
    out = {}
    for p in sorted((DATASET / "cases").glob("*.json")):
        d = json.loads(p.read_text())
        out[d["case_id"]] = d
    return out


def _upstream(case: dict) -> tuple[str, str] | None:
    url = (case.get("source") or {}).get("commit_url") or ""
    m = re.search(r"github\.com/([^/]+/[^/]+)/commit/([0-9a-f]{40})\b", url)
    return (m.group(1), m.group(2)) if m else None


def cmd_select(args: argparse.Namespace) -> None:
    cases = _cases()
    ids = sorted(
        cid for cid, c in cases.items() if c.get("split") == "heldout" and _upstream(c) is not None
    )
    pick = sorted(random.Random(SEED).sample(ids, min(args.n, len(ids))))
    args.work.mkdir(parents=True, exist_ok=True)
    (args.work / "selection.json").write_text(json.dumps({"seed": SEED, "ids": pick}, indent=1))
    print(f"{len(pick)} of {len(ids)} held-out cases selected (seed {SEED})")


def _head_sha(repo: str, sha: str, kind: str) -> str:
    if kind == "clean-commit":
        return sha
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/commits/{sha}", "--jq", ".parents[0].sha"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    parent = out.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", parent):
        raise RuntimeError(f"no parent for {repo}@{sha}")
    return parent


def _extract(repo: str, sha: str, dest: Path) -> int:
    from ido.review.repo_context import LANG_BY_EXT

    url = f"https://codeload.github.com/{repo}/tar.gz/{sha}"
    req = urllib.request.Request(url, headers={"User-Agent": "ido-bench-pilot"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = resp.read(MAX_TAR_BYTES + 1)
    if len(data) > MAX_TAR_BYTES:
        raise RuntimeError("tarball too large")
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            if not m.isfile() or m.size > MAX_FILE_BYTES:
                continue
            parts = m.name.split("/")[1:]  # drop the "<repo>-<sha>/" prefix
            if not parts or any(p in ("", ".", "..") for p in parts):
                continue
            rel = "/".join(parts)
            if Path(rel).suffix.lower() not in LANG_BY_EXT:
                continue
            f = tar.extractfile(m)
            if f is None:
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(f.read())
            n += 1
    return n


def cmd_fetch(args: argparse.Namespace) -> None:
    cases = _cases()
    sel = json.loads((args.work / "selection.json").read_text())["ids"]
    status = {}
    status_path = args.work / "fetch.json"
    if status_path.exists():
        status = json.loads(status_path.read_text())
    for cid in sel:
        if status.get(cid, {}).get("ok"):
            continue
        case = cases[cid]
        repo, sha = _upstream(case) or ("", "")
        dest = args.work / "trees" / cid
        try:
            head = _head_sha(repo, sha, case["source"].get("kind", ""))
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            n = _extract(repo, head, dest)
            status[cid] = {"ok": True, "repo": repo, "head": head, "files": n}
        except Exception as exc:  # noqa: BLE001 - recorded, case excluded
            status[cid] = {"ok": False, "repo": repo, "error": f"{type(exc).__name__}: {exc}"[:200]}
        print(cid, status[cid])
        status_path.write_text(json.dumps(status, indent=1))


class TreeGitHub:
    """The case's fake GitHub, plus the upstream head tree for other files."""

    def __init__(self, inner, tree: Path, head_sha: str) -> None:  # type: ignore[no-untyped-def]
        self._inner = inner
        self._tree = tree
        self._head = head_sha
        self._diff_paths = {f.get("filename") for f in inner._files}
        self._index: list[str] | None = None

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        return getattr(self._inner, name)

    def _local(self, path: str) -> Path | None:
        p = (self._tree / path).resolve()
        if not str(p).startswith(str(self._tree.resolve()) + "/") or not p.is_file():
            return None
        return p

    def get_file_contents(self, repo: str, path: str, ref: str = "") -> str:
        if path in self._diff_paths or ref != self._head:
            return self._inner.get_file_contents(repo, path, ref=ref)
        p = self._local(path)
        if p is None:
            from ido.github.client import GitHubError

            raise GitHubError(404, "Not Found")
        return p.read_text(encoding="utf-8", errors="replace")

    def get_file_contents_fast(
        self, repo: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> str:
        return self.get_file_contents(repo, path, ref=ref)

    def list_directory(
        self, repo: str, path: str, ref: str = "", *, timeout: float = 5.0
    ) -> list[dict]:
        d = (self._tree / path).resolve() if path else self._tree.resolve()
        if not d.is_dir() or not str(d).startswith(str(self._tree.resolve())):
            from ido.github.client import GitHubError

            raise GitHubError(404, "Not Found")
        rel = d.relative_to(self._tree.resolve())
        out = []
        for e in sorted(d.iterdir()):
            p = f"{rel}/{e.name}" if str(rel) != "." else e.name
            out.append({"name": e.name, "path": p, "type": "dir" if e.is_dir() else "file"})
        return out

    def search_code(
        self, repo: str, term: str, *, per_page: int = 20, timeout: float = 5.0
    ) -> dict:
        if self._index is None:
            root = self._tree.resolve()
            self._index = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
        pat = re.compile(rf"(?<![\w$]){re.escape(term)}(?![\w$])")
        hits = []
        for rel in self._index:
            try:
                text = (self._tree / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if pat.search(text):
                hits.append(rel)
                if len(hits) >= per_page:
                    break
        return {"paths": hits, "remaining": 9, "reset": None}


def cmd_run(args: argparse.Namespace) -> None:
    import os

    import ido.bench.runner as runner

    status = json.loads((args.work / "fetch.json").read_text())
    ids = [c for c, s in status.items() if s.get("ok")]
    subset = args.work / "subset"
    if subset.exists():
        shutil.rmtree(subset)
    (subset / "cases").mkdir(parents=True)
    for cid in ids:
        shutil.copy(DATASET / "cases" / f"{cid}.json", subset / "cases" / f"{cid}.json")
    original = runner.fake_github

    def fake_github(case):  # type: ignore[no-untyped-def]
        return TreeGitHub(original(case), args.work / "trees" / case.case_id, runner.HEAD_SHA)

    runner.fake_github = fake_github
    os.environ["IDO_REPO_CONTEXT"] = "true" if args.context == "on" else "false"
    out_dir = args.work / f"results-{args.context}"
    result = runner.run_bench(
        dataset_dir=subset,
        configs=["single"],
        llm_mode="real",
        split="all",
        results_dir=out_dir,
        max_usd=args.max_usd,
    )
    print(json.dumps(result.get("paths"), indent=1))


def _load(path: str) -> dict[str, dict]:
    report = json.loads(Path(path).read_text())
    data = next(iter(report["configs"].values()))
    return {r["case_id"]: r for r in data["cases"]}


def _prf(rows: list[dict]) -> tuple[float, float, float]:
    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    bugs = sum(r["bugs"] for r in rows)
    p = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / bugs if bugs else 0.0
    f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
    return p, rc, f1


def cmd_compare(args: argparse.Namespace) -> None:
    a, b = _load(args.off), _load(args.on)
    ids = sorted(set(a) & set(b))
    rng = random.Random(7)
    deltas: list[tuple[float, float, float]] = []
    for _ in range(5000):
        s = [rng.choice(ids) for _ in ids]
        pa, ra, fa = _prf([a[i] for i in s])
        pb, rb, fb = _prf([b[i] for i in s])
        deltas.append((pb - pa, rb - ra, fb - fa))
    pa, ra, fa = _prf([a[i] for i in ids])
    pb, rb, fb = _prf([b[i] for i in ids])
    print(f"cases {len(ids)} (bugs {sum(a[i]['bugs'] for i in ids)})")
    for k, name, va, vb in ((0, "precision", pa, pb), (1, "recall", ra, rb), (2, "F1", fa, fb)):
        ds = sorted(d[k] for d in deltas)
        lo, hi = ds[int(0.025 * len(ds))], ds[int(0.975 * len(ds))]
        print(
            f"{name:9} off {va:.3f} on {vb:.3f} diff {vb - va:+.3f} 95% CI [{lo:+.3f}, {hi:+.3f}]"
        )
    clean = [i for i in ids if a[i]["bugs"] == 0]
    fa_ = sum(1 for i in clean if a[i]["fp"] > 0)
    fb_ = sum(1 for i in clean if b[i]["fp"] > 0)
    print(f"clean PRs flagged: off {fa_}/{len(clean)}  on {fb_}/{len(clean)}")
    gained = [i for i in ids if b[i]["tp"] > a[i]["tp"]]
    lost = [i for i in ids if b[i]["tp"] < a[i]["tp"]]
    print(f"bugs newly caught: {gained}\nbugs newly missed: {lost}")
    ca = sum(a[i]["cost_usd"] or 0 for i in ids)
    cb = sum(b[i]["cost_usd"] or 0 for i in ids)
    print(
        f"USD off {ca:.4f} ({ca / len(ids):.5f}/review)  on {cb:.4f} ({cb / len(ids):.5f}/review)"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=DEFAULT_WORK)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--n", type=int, default=50)
    sub.add_parser("fetch")
    r = sub.add_parser("run")
    r.add_argument("--context", choices=["on", "off"], required=True)
    r.add_argument("--max-usd", type=float, default=1.5)
    c = sub.add_parser("compare")
    c.add_argument("off")
    c.add_argument("on")
    args = ap.parse_args()
    {"select": cmd_select, "fetch": cmd_fetch, "run": cmd_run, "compare": cmd_compare}[args.cmd](
        args
    )


if __name__ == "__main__":
    sys.exit(main())
