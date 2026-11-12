"""Pipeline hook: gather the agents' context through MCP (IDO_CONTEXT_VIA_MCP).

Replaces the direct glue of context v1 when switched on. One MCP session per
review makes these calls:

  find_related_files  -> get_file_at_ref (each related file, line-capped)
  get_static_findings -> rule hits rendered as trusted tool output
  get_repo_learnings  -> the repo's remembered false positives

The diff itself is still fetched by the pipeline's git step (it is the
review's input, needed before any agent runs); `get_pr_diff` is served for
external agents (Claude Code / Desktop) and parity checks.

Failure policy matches context v1: enrichment can never fail a review. Any
error degrades to the plain diff context and is reported in the returned
info dict, which the pipeline writes into the `context_built` audit event.
"""

from __future__ import annotations

import logging
from typing import Any

from ido.core.config import get_settings
from ido.mcp.client import McpContextClient
from ido.review.context import ReviewContext

logger = logging.getLogger("ido.mcp")

RELATED_LINE_CAP = 120


def _build_client(github: Any, repo_full_name: str, session_factory: Any) -> McpContextClient:
    """stdio child for a real GitHub client; in-process for fakes/local sources."""
    from ido.github.client import GitHubClient
    from ido.mcp.server import build_server
    from ido.mcp.tools import IdoContextTools, db_learnings_provider

    settings = get_settings()
    if settings.mcp_transport == "stdio" and isinstance(github, GitHubClient):
        token = github._pat or ""
        if not token and github.installation_id is not None:
            from ido.github.auth import get_token_source

            token = get_token_source().token_for(github.installation_id)
        return McpContextClient.stdio_for_repo(
            repo_full_name, token=token, timeout_seconds=settings.mcp_timeout_seconds
        )
    tools = IdoContextTools(
        source=github,
        allowed_repos={repo_full_name},
        learnings_provider=(
            db_learnings_provider(session_factory, close=False) if session_factory else None
        ),
    )
    return McpContextClient(build_server(tools), timeout_seconds=settings.mcp_timeout_seconds)


def enrich_context(
    ctx: ReviewContext,
    *,
    github: Any,
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
    session_factory: Any = None,
    client: McpContextClient | None = None,
) -> dict:
    """Fill ctx.related / ctx.static_hints / ctx.learnings via MCP. Returns audit info."""
    settings = get_settings()
    info: dict = {"via": "mcp", "transport": None, "tools_called": [], "errors": []}
    try:
        client = client or _build_client(github, repo_full_name, session_factory)
        info["transport"] = client.transport
        first = client.call_many(
            [
                (
                    "find_related_files",
                    {
                        "repo": repo_full_name,
                        "pr_number": pr_number,
                        "ref": head_sha,
                        "max_files": settings.related_files_max,
                    },
                ),
                ("get_static_findings", {"repo": repo_full_name, "pr_number": pr_number}),
                ("get_repo_learnings", {"repo": repo_full_name, "limit": 20}),
            ]
        )
        info["tools_called"] += ["find_related_files", "get_static_findings", "get_repo_learnings"]
        related, static, learnings = first

        if isinstance(related, dict) and related.get("related"):
            paths = [r["path"] for r in related["related"]]
            contents = client.call_many(
                [
                    (
                        "get_file_at_ref",
                        {
                            "repo": repo_full_name,
                            "path": p,
                            "ref": head_sha,
                            "max_lines": RELATED_LINE_CAP,
                        },
                    )
                    for p in paths
                ]
            )
            info["tools_called"] += ["get_file_at_ref"] * len(paths)
            for path, got in zip(paths, contents, strict=True):
                if isinstance(got, dict) and got.get("found"):
                    text = got["content"] + ("\n... (truncated)" if got.get("truncated") else "")
                    ctx.related.append((path, text))
                elif isinstance(got, Exception):
                    info["errors"].append(f"get_file_at_ref: {got}")
        elif isinstance(related, Exception):
            info["errors"].append(f"find_related_files: {related}")

        if isinstance(static, dict):
            ctx.static_hints = list(static.get("findings", []))
        else:
            info["errors"].append(f"get_static_findings: {static}")
        if isinstance(learnings, dict):
            ctx.learnings = list(learnings.get("learnings", []))
        else:
            info["errors"].append(f"get_repo_learnings: {learnings}")
    except Exception as exc:  # noqa: BLE001 - degrade to plain diff context
        logger.warning("MCP context enrichment failed, using diff-only context: %s", exc)
        info["errors"].append(f"session: {type(exc).__name__}: {exc}"[:300])
    info["related_files"] = [p for p, _ in ctx.related]
    info["static_hints"] = len(ctx.static_hints)
    info["learnings"] = len(ctx.learnings)
    return info


def maybe_enrich(
    session: Any,
    ctx: ReviewContext,
    *,
    github: Any,
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
) -> dict | None:
    """The pipelines' one-line hook: None (and no work) unless IDO_CONTEXT_VIA_MCP."""
    if not get_settings().context_via_mcp:
        return None
    return enrich_context(
        ctx,
        github=github,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        head_sha=head_sha,
        session_factory=lambda: session,
    )
