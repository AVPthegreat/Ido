"""Fetch every PR's reviews, inline comments and conversation comments (raw JSON).

Writes $H2H_BENCH/raw/<case_id>.json (raw/ is git-excluded,
outside the tracked tree)."""

import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

R = "AVPthegreat/ido-benchmark"
STATE = os.environ["H2H_WORK"] + "/state.json"
RAW = os.environ["H2H_BENCH"] + "/raw"
os.makedirs(RAW, exist_ok=True)


def api(path):
    p = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", f"repos/{R}/{path}"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if p.returncode:
        raise RuntimeError(p.stderr[-300:])
    pages = json.loads(p.stdout)
    if isinstance(pages, list) and pages and isinstance(pages[0], list):
        return [x for pg in pages for x in pg]
    return pages[0] if isinstance(pages, list) and len(pages) == 1 else pages


state = json.loads(Path(STATE).read_text())
only = set(sys.argv[1:])
for cid, s in state.items():
    if only and cid not in only:
        continue
    n = s["pr"]
    out = {
        "case_id": cid,
        "pr": n,
        "opened_at": s["opened_at"],
        "pull": api(f"pulls/{n}"),
        "reviews": api(f"pulls/{n}/reviews?per_page=100"),
        "review_comments": api(f"pulls/{n}/comments?per_page=100"),
        "issue_comments": api(f"issues/{n}/comments?per_page=100"),
        "fetched_at": datetime.datetime.now(datetime.UTC).isoformat(),
    }
    Path(f"{RAW}/{cid}.json").write_text(json.dumps(out, indent=1))
    who = sorted(
        {
            x["user"]["login"]
            for k in ("reviews", "review_comments", "issue_comments")
            for x in out[k]
        }
    )
    print(cid, n, len(out["review_comments"]), who, flush=True)
