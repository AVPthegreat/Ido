"""Open one PR per real_v1 case, paced (default: one every 300 s = 6 per 30 min).

State: $H2H_WORK/state.json  {case_id: {pr, branch, opened_at}}
Resumable: cases already in state are skipped.
"""

import datetime
import glob
import json
import os
import random
import subprocess
import time
from pathlib import Path

DS = str(Path(__file__).resolve().parents[1] / "eval/datasets/real_v1/cases")
REPO_DIR = os.environ["H2H_BENCH"]
R = "AVPthegreat/ido-benchmark"
STATE = os.environ["H2H_WORK"] + "/state.json"
GAP = int(os.environ.get("GAP", "300"))
LIMIT = int(os.environ.get("LIMIT", "999"))


def sh(*a, check=True, timeout=120):
    p = subprocess.run(a, cwd=REPO_DIR, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise SystemExit(f"FAILED {a}: {p.stderr[-500:]}")
    return p.stdout.strip()


state = json.loads(Path(STATE).read_text()) if os.path.exists(STATE) else {}
ids = sorted(os.path.basename(f)[:-5] for f in glob.glob(DS + "/*.json"))
random.Random(66).shuffle(ids)
sh("git", "fetch", "-q", "origin")
opened = 0
for cid in ids:
    if cid in state:
        continue
    if opened >= LIMIT:
        break
    if opened:
        time.sleep(GAP)
    c = json.loads(Path(f"{DS}/{cid}.json").read_text())
    br = f"case/{cid}"
    sh("git", "checkout", "-q", "-B", br, "origin/main")
    for path, text in c["head_files"].items():
        out = os.path.join(REPO_DIR, "cases", cid, path)
        assert os.path.exists(out), out
        with open(out, "w", newline="") as fh:
            fh.write(text)
    sh("git", "add", "-A", "cases")
    sh(
        "git",
        "-c",
        "user.name=Ido benchmark",
        "-c",
        "user.email=noreply@anthropic.com",
        "commit",
        "-q",
        "-m",
        c["pr_title"],
    )
    sh("git", "push", "-q", "-u", "origin", br)
    url = sh(
        "gh",
        "pr",
        "create",
        "-R",
        R,
        "--base",
        "main",
        "--head",
        br,
        "--title",
        c["pr_title"],
        "--body",
        c.get("pr_description") or "",
    )
    now = datetime.datetime.now(datetime.UTC).isoformat()
    state[cid] = {"pr": int(url.rsplit("/", 1)[1]), "url": url, "branch": br, "opened_at": now}
    Path(STATE).write_text(json.dumps(state, indent=1))
    opened += 1
    print(now, cid, url, flush=True)
sh("git", "checkout", "-q", "main", check=False)
print("done", len(state), "in state", flush=True)
