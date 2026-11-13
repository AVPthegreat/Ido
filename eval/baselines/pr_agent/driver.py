"""Run PR-Agent's `/review` on a local git repo and print its issues as JSON.

Runs INSIDE PR-Agent's own virtualenv (see requirements.txt and
scripts/setup_pr_agent_baseline.sh), never inside Ido's: PR-Agent pins
pydantic, starlette, litellm and fastapi to exact versions that would fight
Ido's lockfile. Ido talks to it only through this process boundary.

    cd <repo with branch `case` checked out, base branch `main`>
    <pragent-venv>/bin/python driver.py --target main [--fake] [--model M]

stdout (one JSON object):
  {"issues": [{"file", "start_line", "end_line", "header", "content"}],
   "usage": {"prompt_tokens", "completion_tokens", "cost_usd"}, "model", "error"}

--fake swaps PR-Agent's LiteLLM handler for a scripted handler (no network,
no key): it reports the first added line of each file. That checks the
plumbing (git provider, prompt build, YAML parse); it is not a baseline.
Real runs use PR-Agent's LiteLLM handler with the standard provider env vars
(e.g. ANTHROPIC_API_KEY or OPENAI_API_KEY) and --model.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
import time


def _fake_handler_class():
    from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler

    class FakeHandler(BaseAiHandler):
        def __init__(self) -> None:
            self.calls = 0

        @property
        def deployment_id(self):
            return None

        async def chat_completion(self, model, system, user, temperature=0.2, img_path=None):
            self.calls += 1
            issues = []
            current = None
            for line in user.splitlines():
                m = re.match(r"^## File: '(.+)'", line)
                if m:
                    current = m.group(1)
                    continue
                m = re.match(r"^(\d+)\s+\+(.*\S.*)$", line)
                if current and m:
                    issues.append((current, int(m.group(1))))
                    current = None
            body = ["```yaml", "review:", "  estimated_effort_to_review_[1-5]: 1"]
            body.append("  key_issues_to_review:" + ("" if issues else " []"))
            for path, n in issues:
                body += [
                    "    - relevant_file: |",
                    f"        {path}",
                    "      issue_header: |",
                    "        Possible Bug",
                    "      issue_content: |",
                    "        fake handler: first added line",
                    f"      start_line: {n}",
                    f"      end_line: {n}",
                ]
            body += ["  security_concerns: |", "    No", "```"]
            return "\n".join(body), "stop"

    return FakeHandler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default="main")
    parser.add_argument("--model", default="")
    parser.add_argument("--fake", action="store_true")
    args = parser.parse_args()

    import litellm
    from pr_agent.algo.utils import load_yaml
    from pr_agent.config_loader import get_settings
    from pr_agent.tools.pr_reviewer import PRReviewer

    settings = get_settings()
    settings.set("config.git_provider", "local")
    settings.set("config.publish_output", False)
    settings.set("config.publish_output_progress", False)
    settings.set("pr_reviewer.require_security_review", True)
    settings.set("pr_reviewer.num_max_findings", 8)
    if args.model:
        settings.set("config.model", args.model)
        settings.set("config.fallback_models", [])

    usage = {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}

    def track(kwargs, response, start, end):  # litellm success callback
        u = getattr(response, "usage", None)
        if u is not None:
            usage["prompt_tokens"] += int(getattr(u, "prompt_tokens", 0) or 0)
            usage["completion_tokens"] += int(getattr(u, "completion_tokens", 0) or 0)
        # unknown price: tokens are still reported
        with contextlib.suppress(Exception):
            usage["cost_usd"] += float(litellm.completion_cost(completion_response=response))

    litellm.success_callback = [track]
    # PR-Agent's LiteLLM handler overwrites litellm.success_callback from its own
    # config, so the callback above never fires; wrap the handler's acompletion
    # instead (it imports the function by name) so usage is always counted.
    with contextlib.suppress(ImportError):
        from pr_agent.algo.ai_handlers import litellm_ai_handler as _handler

        _inner = _handler.acompletion

        async def _tracked(*a, **kw):  # type: ignore[no-untyped-def]
            response = await _inner(*a, **kw)
            track(kw, response, None, None)
            return response

        _handler.acompletion = _tracked

    out: dict = {"issues": [], "usage": usage, "model": settings.config.model, "error": ""}
    start = time.perf_counter()
    try:
        if args.fake:
            reviewer = PRReviewer(args.target, ai_handler=_fake_handler_class())
        else:
            reviewer = PRReviewer(args.target)
        asyncio.run(reviewer.run())
        data = reviewer.prediction_data
        if data is None and reviewer.prediction:
            data = load_yaml(reviewer.prediction)
        issues = ((data or {}).get("review") or {}).get("key_issues_to_review") or []
        for item in issues if isinstance(issues, list) else []:
            out["issues"].append(
                {
                    "file": str(item.get("relevant_file", "")).strip(),
                    "start_line": int(item.get("start_line") or 0),
                    "end_line": int(item.get("end_line") or item.get("start_line") or 0),
                    "header": str(item.get("issue_header", "")).strip(),
                    "content": str(item.get("issue_content", "")).strip(),
                }
            )
    except Exception as exc:  # noqa: BLE001 - reported to the runner
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    out["latency_ms"] = round((time.perf_counter() - start) * 1000, 1)
    sys.stdout.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
