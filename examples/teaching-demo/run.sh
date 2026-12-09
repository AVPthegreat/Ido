#!/usr/bin/env sh
# Offline teaching-mode showcase: no network, no API key, temp database.
# Prints what the student sees on their pull request and what faculty see.
# Usage: examples/teaching-demo/run.sh [--json]
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../.."
UV=${UV:-uv}
exec timeout 120 "$UV" run ido teaching-demo --dir "$here" "$@"
