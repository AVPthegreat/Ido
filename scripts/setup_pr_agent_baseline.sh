#!/usr/bin/env sh
# Create the isolated PR-Agent virtualenv used by `ido eval run --config pragent`.
# Usage: sh scripts/setup_pr_agent_baseline.sh [venv-dir]   (default: .venv-pragent)
# Then:  export IDO_PRAGENT_PYTHON=<venv-dir>/bin/python
set -eu
VENV="${1:-.venv-pragent}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
uv venv -p 3.12 "$VENV"
uv pip install --python "$VENV/bin/python" -r "$HERE/eval/baselines/pr_agent/requirements.txt"
"$VENV/bin/python" -c "import pr_agent; print('pr-agent ready')"
echo "export IDO_PRAGENT_PYTHON=$VENV/bin/python"
