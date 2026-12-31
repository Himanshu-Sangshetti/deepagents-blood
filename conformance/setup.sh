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

# What some checks need beyond the SDK's own dependencies, each set in a folder of its own: upstream's examples, and the
# checkpointers an application brings, with a PostgreSQL server for one of them.
extras() {
    for name in example swap; do
        case $name in example) pins=conformance/examples-requirements.txt ;; *) pins=conformance/$name-requirements.txt ;; esac
        if cmp -s "$pins" ".upstream/$name-deps.txt"; then continue; fi
        rm -rf ".upstream/$name-deps"
        uv pip install -q --python .venv/bin/python --target ".upstream/$name-deps" --no-deps -r "$pins"
        cp "$pins" ".upstream/$name-deps.txt"
    done
}

if [ "$(cat .upstream/ready 2>/dev/null)" = "$commit" ]; then
    extras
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
extras
