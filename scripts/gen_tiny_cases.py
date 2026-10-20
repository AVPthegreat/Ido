"""One-shot generator for eval/datasets/tiny/cases/*.json (kept for regeneration)."""

from __future__ import annotations

import json
from pathlib import Path

CASES = [
    {
        "case_id": "off_by_one_sum",
        "bug_type": "off-by-one",
        "language": "python",
        "pr_title": "Add total helper",
        "pr_description": "Adds a total() helper for summing item lists.",
        "files": [
            {
                "filename": "src/billing.py",
                "status": "modified",
                "patch": (
                    "--- a/src/billing.py\n+++ b/src/billing.py\n"
                    "@@ -1,3 +1,5 @@ def total(items, n):\n"
                    " def total(items, n):\n"
                    "     total = 0\n"
                    "+    for i in range(0, n + 1):\n"
                    "+        total += items[i]\n"
                    "     return total\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/billing.py",
                "line_start": 3,
                "line_end": 4,
                "category": "correctness",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "none_deref_user",
        "bug_type": "missing-null-check",
        "language": "python",
        "pr_title": "Show user city on profile",
        "pr_description": "Prints the user's city on the profile page.",
        "files": [
            {
                "filename": "src/profile.py",
                "status": "modified",
                "patch": (
                    "--- a/src/profile.py\n+++ b/src/profile.py\n"
                    "@@ -1,3 +1,4 @@ def display_city(user_id):\n"
                    " def display_city(user_id):\n"
                    "     user = find_user(user_id)  # returns None when the id is unknown\n"
                    "+    print(user.name.upper())\n"
                    '     return "ok"\n'
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/profile.py",
                "line_start": 3,
                "line_end": 3,
                "category": "correctness",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "sql_injection_concat",
        "bug_type": "injection",
        "language": "python",
        "pr_title": "User lookup by name",
        "pr_description": "Adds a lookup endpoint helper.",
        "files": [
            {
                "filename": "src/users.py",
                "status": "modified",
                "patch": (
                    "--- a/src/users.py\n+++ b/src/users.py\n"
                    "@@ -1,2 +1,3 @@ def find_user(name):\n"
                    " def find_user(name):\n"
                    '+    cursor.execute("SELECT * FROM users WHERE name = \'" + name + "\'")\n'
                    "     return cursor.fetchone()\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/users.py",
                "line_start": 2,
                "line_end": 2,
                "category": "security",
                "severity": "critical",
            }
        ],
    },
    {
        "case_id": "hardcoded_api_key",
        "bug_type": "hardcoded-secret",
        "language": "python",
        "pr_title": "Configure API client",
        "pr_description": "Wires up the internal API client.",
        "files": [
            {
                "filename": "src/client.py",
                "status": "modified",
                "patch": (
                    "--- a/src/client.py\n+++ b/src/client.py\n"
                    '@@ -1,2 +1,3 @@ CLIENT = ApiClient(host="api.internal")\n'
                    ' CLIENT = ApiClient(host="api.internal")\n'
                    '+CLIENT.api_key = "sk-live-9f8e7d6c5b4a3210fedcba9876543210"\n'
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/client.py",
                "line_start": 2,
                "line_end": 2,
                "category": "security",
                "severity": "critical",
            }
        ],
    },
    {
        "case_id": "swallowed_exception",
        "bug_type": "swallowed-exception",
        "language": "python",
        "pr_title": "Make record sync resilient",
        "pr_description": "Sync should not stop on a single bad record.",
        "files": [
            {
                "filename": "src/sync.py",
                "status": "modified",
                "patch": (
                    "--- a/src/sync.py\n+++ b/src/sync.py\n"
                    "@@ -1,4 +1,6 @@ def sync_records(records):\n"
                    " def sync_records(records):\n"
                    "     for record in records:\n"
                    "         try:\n"
                    "             save(record)\n"
                    "+        except Exception:\n"
                    "+            pass\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/sync.py",
                "line_start": 5,
                "line_end": 6,
                "category": "correctness",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "missing_await",
        "bug_type": "missing-await",
        "language": "python",
        "pr_title": "Add stats to dashboard",
        "pr_description": "Dashboard now includes computed stats. compute_stats is async.",
        "files": [
            {
                "filename": "src/dashboard.py",
                "status": "modified",
                "patch": (
                    "--- a/src/dashboard.py\n+++ b/src/dashboard.py\n"
                    "@@ -1,2 +1,3 @@ async def dashboard(user_id):\n"
                    " async def dashboard(user_id):\n"
                    "+    stats = compute_stats(user_id)\n"
                    "     return render(stats)\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/dashboard.py",
                "line_start": 2,
                "line_end": 2,
                "category": "correctness",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "deleted_positive_check",
        "bug_type": "deleted-check",
        "language": "python",
        "pr_title": "Simplify withdraw",
        "pr_description": "Removes redundant validation from withdraw().",
        "files": [
            {
                "filename": "src/bank.py",
                "status": "modified",
                "patch": (
                    "--- a/src/bank.py\n+++ b/src/bank.py\n"
                    "@@ -1,4 +1,3 @@ def withdraw(account, amount):\n"
                    " def withdraw(account, amount):\n"
                    "-    if amount <= 0:\n"
                    '-        raise ValueError("amount must be positive")\n'
                    "     account.balance -= amount\n"
                    "     return account.balance\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/bank.py",
                "line_start": 2,
                "line_end": 2,
                "category": "correctness",
                "severity": "critical",
            }
        ],
    },
    {
        "case_id": "race_check_then_act",
        "bug_type": "race",
        "language": "python",
        "pr_title": "Cache sessions",
        "pr_description": "Avoid rebuilding sessions on every call.",
        "files": [
            {
                "filename": "src/sessions.py",
                "status": "modified",
                "patch": (
                    "--- a/src/sessions.py\n+++ b/src/sessions.py\n"
                    "@@ -1,2 +1,4 @@ def get_session(key):\n"
                    " def get_session(key):\n"
                    "+    if key not in _cache:\n"
                    "+        _cache[key] = create_session(key)\n"
                    "     return _cache[key]\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/sessions.py",
                "line_start": 2,
                "line_end": 3,
                "category": "concurrency",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "n_plus_one_query",
        "bug_type": "n-plus-one",
        "language": "python",
        "pr_title": "Order totals report",
        "pr_description": "Computes totals across orders.",
        "files": [
            {
                "filename": "src/report.py",
                "status": "modified",
                "patch": (
                    "--- a/src/report.py\n+++ b/src/report.py\n"
                    "@@ -1,4 +1,5 @@ def order_totals(orders):\n"
                    " def order_totals(orders):\n"
                    "     total = 0\n"
                    "     for order in orders:\n"
                    "+        total += sum(item.price for item in Items.query.filter_by(order_id=order.id))\n"
                    "     return total\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/report.py",
                "line_start": 4,
                "line_end": 4,
                "category": "performance",
                "severity": "medium",
            }
        ],
    },
    {
        "case_id": "path_traversal",
        "bug_type": "broken-path",
        "language": "python",
        "pr_title": "Serve report files",
        "pr_description": "Reads a report file for the requested name.",
        "files": [
            {
                "filename": "src/reports.py",
                "status": "modified",
                "patch": (
                    "--- a/src/reports.py\n+++ b/src/reports.py\n"
                    "@@ -1,2 +1,3 @@ def read_report(base_dir, filename):\n"
                    " def read_report(base_dir, filename):\n"
                    '+    path = base_dir + "/" + filename\n'
                    "     return open(path).read()\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/reports.py",
                "line_start": 2,
                "line_end": 2,
                "category": "security",
                "severity": "critical",
            }
        ],
    },
    {
        "case_id": "ts_null_deref",
        "bug_type": "missing-null-check",
        "language": "typescript",
        "pr_title": "Add displayName helper",
        "pr_description": "Shows the user's profile name in the header.",
        "files": [
            {
                "filename": "src/user.ts",
                "status": "modified",
                "patch": (
                    "--- a/src/user.ts\n+++ b/src/user.ts\n"
                    "@@ -1,2 +1,4 @@ export function displayName(users: User[], id: number): string {\n"
                    " export function displayName(users: User[], id: number): string {\n"
                    "+  const user = users.find((u) => u.id === id);\n"
                    "+  return user.profile.name;\n"
                    " }\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/user.ts",
                "line_start": 3,
                "line_end": 3,
                "category": "correctness",
                "severity": "high",
            }
        ],
    },
    {
        "case_id": "resource_leak_open",
        "bug_type": "resource-leak",
        "language": "python",
        "pr_title": "Load config helper",
        "pr_description": "Reads the service config from disk.",
        "files": [
            {
                "filename": "src/config.py",
                "status": "modified",
                "patch": (
                    "--- a/src/config.py\n+++ b/src/config.py\n"
                    "@@ -1,2 +1,3 @@ def load_config(path):\n"
                    " def load_config(path):\n"
                    "+    handle = open(path)\n"
                    "     return handle.read()\n"
                ),
            }
        ],
        "ground_truth": [
            {
                "file_path": "src/config.py",
                "line_start": 2,
                "line_end": 2,
                "category": "correctness",
                "severity": "medium",
            }
        ],
    },
    {
        "case_id": "clean_parse_helper",
        "bug_type": "clean",
        "language": "python",
        "pr_title": "Add parse_pair helper",
        "pr_description": "Splits key:value text with validation.",
        "files": [
            {
                "filename": "src/parsing.py",
                "status": "modified",
                "patch": (
                    "--- a/src/parsing.py\n+++ b/src/parsing.py\n"
                    "@@ -1,2 +1,6 @@ def parse_pair(text):\n"
                    " def parse_pair(text):\n"
                    '+    left, _, right = text.partition(":")\n'
                    "+    if not right:\n"
                    '+        raise ValueError("missing separator")\n'
                    "+    return left.strip(), right.strip()\n"
                ),
            }
        ],
        "ground_truth": [],
    },
    {
        "case_id": "clean_ts_docstring",
        "bug_type": "clean",
        "language": "typescript",
        "pr_title": "Document sum()",
        "pr_description": "Adds a doc comment to the sum helper.",
        "files": [
            {
                "filename": "src/math.ts",
                "status": "modified",
                "patch": (
                    "--- a/src/math.ts\n+++ b/src/math.ts\n"
                    "@@ -1,2 +1,4 @@\n"
                    "+/** Sums all numbers, empty list sums to 0. */\n"
                    " export function sum(xs: number[]): number {\n"
                    "   return xs.reduce((a, b) => a + b, 0);\n"
                    " }\n"
                ),
            }
        ],
        "ground_truth": [],
    },
]


def main() -> None:
    out = Path("eval/datasets/tiny/cases")
    out.mkdir(parents=True, exist_ok=True)
    for case in CASES:
        target = out / f"{case['case_id']}.json"
        target.write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {target}")


if __name__ == "__main__":
    main()
