"""Synchronous MCP client for the review pipeline.

The worker stack is synchronous (RQ + sync SQLAlchemy), so each batch of
tool calls runs in one short-lived MCP session inside `anyio.run`. Two
transports, same protocol:

  stdio      `python -m ido.mcp.server --github --repo <owner/name>` as a
             child process (production; the installation token is passed in
             the child's environment, never on the command line)
  inprocess  an MCPServer object over the SDK's in-memory transport (tests,
             the eval harness, and any run whose git source is a fake)
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Sequence
from typing import Any

import anyio
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer


class McpToolError(RuntimeError):
    """The server answered a tool call with isError (refused or failed)."""


def _result_payload(result: Any) -> dict:
    if getattr(result, "is_error", False):
        message = " ".join(getattr(c, "text", "") for c in result.content or [])
        raise McpToolError(message.strip() or "tool error")
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        # MCP wraps non-object return types as {"result": ...}; ours are objects
        return structured.get("result", structured) if len(structured) == 1 else structured
    for block in result.content or []:
        text: str | None = getattr(block, "text", None)
        if text:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
    raise McpToolError("tool returned no JSON object")


class McpContextClient:
    def __init__(
        self,
        server: MCPServer | StdioServerParameters,
        *,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.server = server
        self.timeout_seconds = timeout_seconds
        self.transport = "stdio" if isinstance(server, StdioServerParameters) else "inprocess"

    @classmethod
    def stdio_for_repo(
        cls, repo_full_name: str, *, token: str, with_db: bool = True, timeout_seconds: float = 60
    ) -> McpContextClient:
        env = dict(os.environ)
        env["IDO_GITHUB_TOKEN"] = token
        args = ["-m", "ido.mcp.server", "--github", "--repo", repo_full_name]
        if with_db:
            args.append("--with-db")
        params = StdioServerParameters(command=sys.executable, args=args, env=env)
        return cls(params, timeout_seconds=timeout_seconds)

    async def _run(self, calls: Sequence[tuple[str, dict]]) -> list[dict | Exception]:
        out: list[dict | Exception] = []
        with anyio.fail_after(self.timeout_seconds):
            async with Client(self.server, read_timeout_seconds=self.timeout_seconds) as client:
                for name, arguments in calls:
                    try:
                        out.append(_result_payload(await client.call_tool(name, arguments)))
                    except Exception as exc:  # noqa: BLE001 - per-call isolation
                        out.append(exc)
        return out

    def call_many(self, calls: Sequence[tuple[str, dict]]) -> list[dict | Exception]:
        """Run tool calls in ONE session. Each slot is the payload or the error.

        Safe to call from a thread that already runs an event loop: the
        session then runs on a private worker thread."""
        try:
            import asyncio

            asyncio.get_running_loop()
        except RuntimeError:
            return anyio.run(self._run, calls)

        box: dict[str, Any] = {}

        def worker() -> None:
            try:
                box["value"] = anyio.run(self._run, calls)
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                box["error"] = exc

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join()
        if "error" in box:
            raise box["error"]
        return box["value"]

    def call(self, name: str, arguments: dict) -> dict:
        result = self.call_many([(name, arguments)])[0]
        if isinstance(result, Exception):
            raise result
        return result

    def list_tool_names(self) -> list[str]:
        async def run() -> list[str]:
            async with Client(self.server) as client:
                listed = await client.list_tools()
                return [t.name for t in listed.tools]

        return anyio.run(run)
