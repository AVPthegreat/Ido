"""Write the setup branch content (base files, NOTICE, licenses, README) into the bench clone."""

import glob
import json
import os
import shutil
import sys
from pathlib import Path

DS = str(Path(__file__).resolve().parents[1] / "eval/datasets/real_v1/cases")
REPO = sys.argv[1]
WORK = os.environ["H2H_WORK"]
cases = [json.loads(Path(f).read_text()) for f in sorted(glob.glob(DS + "/*.json"))]
for c in cases:
    for path, text in c["base_files"].items():
        out = os.path.join(REPO, "cases", c["case_id"], path)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", newline="") as fh:
            fh.write(text)
os.makedirs(os.path.join(REPO, "licenses"), exist_ok=True)
for f in glob.glob(WORK + "/licenses/*.txt"):
    shutil.copy(f, os.path.join(REPO, "licenses", os.path.basename(f)))
rows = []
for c in cases:
    s = c["source"]
    adv = (
        f"[{s['advisory']}](https://github.com/advisories/{s['advisory']})"
        if s.get("advisory")
        else "none"
    )
    lic = "licenses/" + s["repo"].replace("/", "__") + ".txt"
    sha = s["commit_url"].rsplit("/", 1)[1][:10]
    files = ", ".join(f"`{p}`" for p in c["base_files"])
    rows.append(
        f"| {c['case_id']} | [{s['repo']}](https://github.com/{s['repo']}) | {files} | [{sha}]({s['commit_url']}) | {adv} | [{s['license']}]({lic}) |"
    )
notice = (
    """# NOTICE: third-party code in this repository

Every file under `cases/` is a short excerpt (one changed region plus surrounding context) of a
file from the open-source project named below, at the commit named below (or its parent). The
excerpts are redistributed under each project's own licence; the full licence text, with its
copyright notice, is in the linked file under `licenses/`. Copyright stays with the original
authors. No upstream project endorses or is affiliated with this benchmark.

"Advisory" names the public GitHub Security Advisory whose fix commit the case was built from;
"none" means the case is an ordinary commit with no known issue.

| case | upstream project | file(s) | commit | advisory | licence |
|---|---|---|---|---|---|
"""
    + "\n".join(rows)
    + "\n"
)
Path(os.path.join(REPO, "NOTICE.md")).write_text(notice)
readme = """# ido-benchmark

A public, reproducible benchmark of AI pull-request reviewers.

**Warning: this repository intentionally contains known-vulnerable code. Do not use any of it.**
The code is copied from public open-source projects at versions that were later fixed by public
security advisories (and from ordinary commits, for comparison). It is here only so that review
tools can be measured on it. Do not copy it into software, do not run it, and do not report the
issues to the upstream projects: every one of them is already public and fixed.

## How it works

- `main` holds one folder per case, `cases/<case_id>/`, with an excerpt of the upstream file(s).
- Each case has a pull request from a branch `case/<case_id>` that changes those excerpts to
  another real upstream version of the same code. Every installed review app reviews every pull
  request with its default settings, and the comments are then scored against known labels.
- The cases are the 87 cases of the `real_v1` dataset (60 with a known issue, 27 ordinary
  commits). Pull requests are never merged.

## Sources and licences

Every case, its upstream project, commit, advisory (if any) and licence are listed in
[`NOTICE.md`](NOTICE.md). The licence texts are in [`licenses/`](licenses/). The excerpts stay
under their original licences and copyright; nothing here relicenses them.
"""
Path(os.path.join(REPO, "README.md")).write_text(readme)
print(len(cases), "cases written")
