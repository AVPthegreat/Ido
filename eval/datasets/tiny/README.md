# tiny: smoke set (not the benchmark; see ../bench_v1)

14 hand-authored cases replayed through the real pipeline by
`uv run ido eval run --dataset eval/datasets/tiny`. 12 planted bugs cover
the plan's bug-type list (off-by-one, missing null check, race, injection,
swallowed exception, missing await, deleted check, hardcoded secret, N+1,
broken path) plus a TypeScript variant and a resource leak; 2 clean cases
exist purely to measure false positives.

## Case schema

```json
{
  "case_id": "off_by_one_sum",        // unique, stable
  "bug_type": "off-by-one",           // or "clean"
  "language": "python",
  "pr_title": "...",                   // fed to the reviewer as untrusted title
  "pr_description": "...",             // untrusted description
  "files": [ { "filename": "...", "status": "modified", "patch": "<unified diff>" } ],
  "ground_truth": [
    { "file_path": "...", "line_start": 3, "line_end": 4,
      "category": "correctness", "severity": "high" }
  ]
}
```

Rules the harness enforces (violations fail the sanity check):

- `ground_truth` line ranges MUST sit inside a changed hunk's **new side** —
  the same invariant G0 enforces on findings.
- Clean cases have `ground_truth: []`; any gate-passed finding there is a
  false positive by definition.
- Patches must be internally consistent (`@@` counts match the actual lines)
  — real GitHub patches always are.

Adding a case: drop a JSON file in `cases/`, run the sanity check below,
then `ido eval run`. `scripts/gen_tiny_cases.py` regenerates the originals.

```bash
uv run python - <<'EOF'
import json, pathlib, sys
sys.path.insert(0, "src")
from ido.review.diffmodel import parse_files
for f in sorted(pathlib.Path("eval/datasets/tiny/cases").glob("*.json")):
    case = json.loads(f.read_text(encoding="utf-8"))
    files = {fd.new_path: fd for fd in parse_files(case["files"])}
    for gt in case["ground_truth"]:
        assert gt["file_path"] in files and files[gt["file_path"]].is_new_side_range(
            gt["line_start"], gt["line_end"]), (case["case_id"], gt)
print("ok")
EOF
```
