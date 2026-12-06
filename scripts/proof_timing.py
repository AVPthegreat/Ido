"""Time one review with proof OFF and ON (fake LLM, fake GitHub, real sandbox).

    timeout 600 uv run python scripts/proof_timing.py --files 20 --findings 3
    timeout 600 uv run python scripts/proof_timing.py --files 19900 --findings 3

Prints, per mode: the time until the review comment is posted, and the time
until every proof is done (the deferred proof job, run straight after the
review here). No network, no model spend: the LLM and GitHub are fakes; the
proof tests really run in the configured sandbox (jail by default).
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

HEAD = "aaa111bbb222ccc333ddd444eee555fff666aaa"
BASE = "0000000000000000000000000000000000000000"
FUNCS = ("alpha", "beta", "gamma", "delta", "epsilon")


def _source(n: int) -> str:
    out = []
    for i, name in enumerate(FUNCS[:n]):
        out += [f"def {name}(x):", f"    return x + {i + 2}"] + [""] * 8
    return "\n".join(out)


def _filler(i: int) -> str:
    return "\n".join(
        [
            f'"""Synthetic module {i}."""',
            "import os",
            "",
            f"VALUE_{i} = {i}",
            "",
            f"class Thing{i}:",
            "    def __init__(self, a, b):",
            "        self.a = a",
            "        self.b = b",
            "",
            "    def total(self):",
            "        return self.a + self.b + len(os.sep)",
            "",
            f"def helper_{i}(items):",
            "    out = []",
            "    for x in items:",
            "        if x % 2:",
            "            out.append(x * 2)",
            "    return out",
            "",
        ]
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=20, help="python files in the head tree")
    ap.add_argument("--findings", type=int, default=3, help="serious findings (1-5)")
    args = ap.parse_args()
    n = max(1, min(len(FUNCS), args.findings))

    tmp = Path(tempfile.mkdtemp(prefix="ido-timing-"))
    os.environ.update(
        {
            "IDO_APP_ENV": "test",
            "IDO_DATABASE_URL": f"sqlite:///{tmp / 'timing.db'}",
            "IDO_REDIS_URL": "redis://localhost:6399/9",
            "IDO_GITHUB_WEBHOOK_SECRET": "x",
            "IDO_ADMIN_TOKEN": "x",
            "IDO_LLM_MODEL": "test-model",
            "IDO_LLM_API_KEY": "",
            "IDO_PIPELINE": "single",
            "IDO_PROOF_MAX_ATTEMPTS": str(n),
            "IDO_PROOF_TIMEOUT_SECONDS": "30",
        }
    )
    os.chdir(tmp)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    import ido.db.models  # noqa: F401
    from ido.core.config import get_settings
    from ido.db.base import Base
    from ido.db.models import Installation, PullRequest, Repository, ReviewJob
    from ido.db.session import get_engine, get_session_factory
    from ido.github.fake import FakeGitHubClient
    from ido.llm.client import FakeLLM

    try:
        from ido.proof import jobs as proof_jobs
    except ImportError:  # before the deferred proof job existed: proofs run inline
        proof_jobs = None
    from ido.repo_config import RepoConfig
    from ido.review.pipeline import run_pipeline

    source = _source(n)
    patch = f"@@ -0,0 +1,{len(source.splitlines())} @@\n" + "\n".join(
        "+" + line for line in source.splitlines()
    )
    files = [{"filename": "src/calc.py", "status": "added", "patch": patch}]
    pull = {
        "number": 7,
        "title": "Add calc helpers",
        "body": "",
        "state": "open",
        "head": {"sha": HEAD, "ref": "feature/x"},
        "base": {"sha": BASE, "ref": "main"},
    }
    findings = [
        {
            "file_path": "src/calc.py",
            "line_start": 10 * i + 2,
            "line_end": 10 * i + 2,
            "category": "correctness",
            "severity": "high",
            "title": f"{name} adds {i + 2} instead of 1",
            "description": f"{name}(x) must return x + 1; it returns x + {i + 2}.",
            "evidence": [f"    return x + {i + 2}"],
            "suggested_fix": "return x + 1",
            "confidence": 0.9,
        }
        for i, name in enumerate(FUNCS[:n])
    ]
    review_response = {"findings": findings, "injection_flag": False, "summary": "bugs"}
    proof_response = {
        "can_prove": True,
        "language": "python",
        "test_code": "from calc import alpha\n\n\ndef test_alpha():\n    assert alpha(1) == 2\n",
        "expected_exception": "AssertionError",
        "explanation": "alpha(1) must be 2",
    }
    contents = {f"src/calc.py@{HEAD}": source}
    for i in range(args.files - 1):
        contents[f"src/pkg{i // 500}/mod{i}.py"] = ""  # placeholder, replaced below
    contents = {
        k if "@" in k else f"{k}@{HEAD}": (_filler(i) if "@" not in k else v)
        for i, (k, v) in enumerate(contents.items())
    }
    contents.update({f"src/pkg{j}/__init__.py@{HEAD}": "" for j in range(args.files // 500 + 1)})
    contents[f"README.md@{BASE}"] = "base\n"

    print(
        f"head tree: {len([k for k in contents if k.endswith('@' + HEAD)])} files, "
        f"{n} serious finding(s), sandbox={get_settings().proof_sandbox}"
    )
    for proof in (False, True):
        os.environ["IDO_PROOF_ENABLED"] = "true" if proof else "false"
        get_settings.cache_clear()
        Base.metadata.drop_all(get_engine())
        Base.metadata.create_all(get_engine())
        session = get_session_factory()()
        inst = Installation(installation_id=1, account_login="org", account_type="Organization")
        session.add(inst)
        session.flush()
        repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/repo")
        session.add(repo)
        session.flush()
        pr = PullRequest(repository_id=repo.id, number=7, head_sha=HEAD)
        session.add(pr)
        session.flush()
        job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=HEAD)
        session.add(job)
        session.commit()
        gh = FakeGitHubClient(pull=pull, files=files, file_contents=contents)

        def select(call: dict) -> dict:
            return proof_response if "ProofAgent" in call["system"] else review_response

        llm = FakeLLM(selector=select)
        queued: list[str] = []
        if proof_jobs is not None:
            proof_jobs.set_enqueuer(queued.append)
        t0 = time.monotonic()
        result = run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=llm,
            github=gh,
            repo_config=RepoConfig(proof=True),
        )
        t_posted = time.monotonic() - t0
        for review_id in queued:
            assert proof_jobs is not None
            proof_jobs.run_proof_job_with(session, review_id=review_id, github=gh, client=llm)
        t_all = time.monotonic() - t0
        from sqlalchemy import select as sa_select

        from ido.db.models import Finding

        statuses = [f.proof_status for f in session.scalars(sa_select(Finding))]
        edits = sum(1 for c in gh.calls if c["op"] in ("update_review_comment", "reply_to_comment"))
        print(
            f"proof {'ON ' if proof else 'OFF'}: posted={result.posted} "
            f"comment posted after {t_posted:6.2f} s; all proofs done after {t_all:6.2f} s; "
            f"proof statuses={statuses}; comment edits={edits}"
        )
        session.close()
        if proof_jobs is not None:
            proof_jobs.set_enqueuer(None)
    import shutil

    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
