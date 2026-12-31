#!/bin/sh
# Everything a commit must pass before it reaches main. CI and the merge queue run exactly this.
set -eu
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

[ "$(blood --version | grep -o '[0-9][0-9.]*' | head -1)" = "$(cat .blood-version)" ] ||
    { echo "check: this is not Blood $(cat .blood-version); run scripts/setup.sh" >&2; exit 1; }
exec python3 scripts/gate.py "$@"
