#!/bin/sh
# Fetch upstream at the pinned commit and build the test environment. Safe to re-run.
#
#   .upstream/repo    the upstream checkout, used for the inventory and the Python benchmarks
#   .upstream/suite   its tests and examples alone, so that `import deepagents` can only find conformance/shim
#   .venv             upstream's locked test dependencies, without deepagents itself
set -eu
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"

field() { python3 -c "import json; print(json.load(open('conformance/upstream.json'))['$1'])"; }
commit=$(field commit)
sdk=.upstream/repo/libs/deepagents

# What upstream's examples need beyond the SDK's own dependencies, for the checks that run them beside the ports.
examples() {
    pins=conformance/examples-requirements.txt
    if cmp -s "$pins" .upstream/example-deps.txt; then return; fi
    rm -rf .upstream/example-deps
    uv pip install -q --python .venv/bin/python --target .upstream/example-deps --no-deps -r "$pins"
    cp "$pins" .upstream/example-deps.txt
}

if [ "$(cat .upstream/ready 2>/dev/null)" = "$commit" ]; then
    examples
    exit 0
fi
rm -rf .upstream .venv
git init -q .upstream/repo
git -C .upstream/repo fetch -q --depth 1 "$(field repo)" "$commit"
git -C .upstream/repo checkout -q FETCH_HEAD

mkdir -p .upstream/suite/libs/deepagents
cp -R .upstream/repo/examples .upstream/suite/
cp -R "$sdk/tests" "$sdk/pyproject.toml" .upstream/suite/libs/deepagents/

uv venv -q --python "$(field python)" .venv
(cd "$sdk" && uv export -q --frozen --all-extras --group test --no-emit-project --no-emit-local --no-hashes) >.upstream/requirements.txt
uv pip install -q --python .venv/bin/python -r .upstream/requirements.txt
echo "$commit" >.upstream/ready
examples
