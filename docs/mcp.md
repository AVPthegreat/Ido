# Ido's MCP server

The spec's TRD names MCP (Model Context Protocol) as "a standardized way to expose GitHub/tooling
context to agents instead of writing brittle custom glue code". Ido ships an MCP server,
`ido-context`, built on the official Python SDK (`mcp==2.3.0`, pinned in `pyproject.toml`).

## Tools (all read-only)

| tool | arguments | returns |
|---|---|---|
| `get_pr_diff` | `repo`, `pr_number`, `max_files=60` | title, head/base SHA, per-file unified patches |
| `get_file_at_ref` | `repo`, `path`, `ref`, `max_lines=400` | file text at a SHA/branch (capped), or `found: false` |
| `find_related_files` | `repo`, `pr_number`, `ref=""`, `max_files=3` | modules imported by the added lines that exist at the ref; on a local checkout also files importing a changed module (callers) |
| `get_static_findings` | `repo`, `pr_number` | static-analysis hits on added lines: rule id, file, line, source (built-in signals + any registered analyser, e.g. Semgrep via `register_static_provider`) |
| `get_repo_learnings` | `repo`, `file_path=""`, `limit=50` | the repo's remembered false positives (learnings table) |

Safety: a server started for one PR refuses every other repository (`--repo`), paths must be
repo-relative with no `..`, refs cannot start with `-`, every output is size-capped, and nothing
writes to GitHub, git or the database. The server's instructions tell the model that file contents
and patches are untrusted data.

## Inside Ido's pipeline

Off by default. Switch on with:

```
IDO_CONTEXT_VIA_MCP=true      # agents' context comes through MCP
IDO_MCP_TRANSPORT=stdio       # default; "inprocess" = SDK in-memory transport
```

For each review the worker starts `python -m ido.mcp.server --github --repo <owner/name> --with-db`
as a child process (installation token passed in the child's environment, never on the command
line), opens one MCP session and calls `find_related_files`, `get_file_at_ref` (per related file),
`get_static_findings` and `get_repo_learnings`. The results become prompt blocks for the reviewer
and every specialist: related files (untrusted), static hits (trusted tool output: rule ids and line
numbers only, no code text) and previously rejected findings (untrusted). The `context_built` audit
event records the transport, the tools called and any errors. Any MCP failure degrades to the
diff-only context; it never fails a review. Runs whose git source is a fake (tests, the benchmark)
use the in-process transport: the same protocol messages, no child process.

What MCP does not do here (honest scope): the agents do not call tools autonomously in a
function-calling loop; the orchestrator calls them on the agents' behalf, once per review. The PR
diff itself is fetched by the pipeline's git step; `get_pr_diff` is there for external agents.

## Standalone: Claude Code, Claude Desktop, any MCP client

Local branch review, no token needed:

```
uv run ido mcp serve --local-repo /path/to/repo --base main
```

GitHub PRs with a personal access token (read-only scopes are enough):

```
IDO_GITHUB_TOKEN=<token> uv run ido mcp serve --github --repo owner/name
```

Claude Code (project `.mcp.json`):

```json
{
  "mcpServers": {
    "ido-context": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/Ido", "ido", "mcp", "serve",
               "--local-repo", "/path/to/repo", "--base", "main"]
    }
  }
}
```

Claude Desktop (`claude_desktop_config.json`, same shape under `mcpServers`). For GitHub mode add
`"env": {"IDO_GITHUB_TOKEN": "<token>"}` and replace the `--local-repo` arguments with
`"--github", "--repo", "owner/name"`. List the tools without a client: `uv run ido mcp tools`.

Code: `src/ido/mcp/` (`tools.py` the tool logic, `server.py` the MCP server, `client.py` the sync
client, `enrich.py` the pipeline hook). Tests: `tests/integration/test_mcp.py` (in-process and a
real stdio child process), `tests/integration/test_mcp_pipeline.py`.
