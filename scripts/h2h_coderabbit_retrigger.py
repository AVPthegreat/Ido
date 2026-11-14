"""CodeRabbit's free OSS plan allows 1 review per hour on this repo. Every hour, ask it
(the documented `@coderabbitai review` comment) to review the next PR, in PR-open order,
that it has not reviewed. Stops at DEADLINE (UTC ISO). Log: cr_triggers.json."""

import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

R = "AVPthegreat/ido-benchmark"
W = os.environ["H2H_WORK"]
LOG = f"{W}/cr_triggers.json"
DEADLINE = datetime.datetime.fromisoformat(sys.argv[1])


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def api(path):
    p = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", f"repos/{R}/{path}"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if p.returncode:
        raise RuntimeError(p.stderr[-200:])
    return [x for pg in json.loads(p.stdout) for x in pg]


def cr_reviewed(n):
    revs = [
        r
        for r in api(f"pulls/{n}/reviews?per_page=100")
        if r["user"]["login"] == "coderabbitai[bot]"
    ]
    if revs:
        return revs[0]["submitted_at"]
    for c in api(f"issues/{n}/comments?per_page=100"):
        b = c["body"] or ""
        if (
            c["user"]["login"] == "coderabbitai[bot]"
            and "summarize by coderabbit.ai" in b
            and "rate limited by coderabbit.ai" not in b
            and "review in progress by coderabbit.ai" not in b
            and "Review skipped" not in b
            and "walkthrough_start" in b
        ):
            return c["updated_at"]
    return None


log = json.loads(Path(LOG).read_text()) if os.path.exists(LOG) else []
last_done = datetime.datetime.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else now()
while now() < DEADLINE:
    try:
        state = json.loads(Path(f"{W}/state.json").read_text())
        order = sorted(state.items(), key=lambda kv: kv[1]["opened_at"])
        pending = [e for e in log if e.get("status") == "pending"]
        if pending:
            e = pending[-1]
            got = cr_reviewed(e["pr"])
            if got:
                e["status"] = "reviewed"
                e["reviewed_at"] = got
                last_done = now()
                Path(LOG).write_text(json.dumps(log, indent=1))
                print("reviewed", e, flush=True)
            elif any(
                c["user"]["login"] == "coderabbitai[bot]"
                and "Review rate limited" in (c["body"] or "")
                and c["created_at"] >= e["triggered_at"][:19] + "Z"
                for c in api(f"issues/{e['pr']}/comments?per_page=100")
            ):
                e["status"] = "rate_limited_reply"
                last_done = now() - datetime.timedelta(seconds=2700)
                Path(LOG).write_text(json.dumps(log, indent=1))
                print("rate limited reply", e, flush=True)
            elif (
                now() - datetime.datetime.fromisoformat(e["triggered_at"])
            ).total_seconds() > 1500:
                e["status"] = "no_review_25min"
                last_done = now()
                Path(LOG).write_text(json.dumps(log, indent=1))
                print("no review in 25 min", e, flush=True)
            else:
                time.sleep(60)
            continue
        if (now() - last_done).total_seconds() < 3720:
            time.sleep(60)
            continue
        triggered = {
            e["pr"]
            for e in log
            if e.get("status") not in ("no_review_25min", "rate_limited_reply") or e.get("retried")
        }
        nxt = None
        for cid, s in order:
            if s["pr"] in triggered:
                continue
            if cr_reviewed(s["pr"]):
                continue
            nxt = (cid, s["pr"])
            break
        if not nxt:
            time.sleep(120)
            continue
        subprocess.run(
            [
                "gh",
                "pr",
                "comment",
                str(nxt[1]),
                "-R",
                R,
                "--body",
                os.environ.get("CR_CMD", "@coderabbitai review"),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        for e in log:
            if e["pr"] == nxt[1]:
                e["retried"] = True
        log.append(
            {
                "case_id": nxt[0],
                "pr": nxt[1],
                "triggered_at": now().isoformat(),
                "status": "pending",
                "cmd": os.environ.get("CR_CMD", "@coderabbitai review"),
            }
        )
        Path(LOG).write_text(json.dumps(log, indent=1))
        print("triggered", nxt, flush=True)
    except Exception as ex:
        print("error", ex, flush=True)
        time.sleep(120)
print("deadline", flush=True)
