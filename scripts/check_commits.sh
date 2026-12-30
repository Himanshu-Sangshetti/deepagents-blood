#!/bin/sh
# check_commits.sh BASE..HEAD: every commit in the range must pass `blood check`, so main can always be bisected.
set -eu
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$PATH"
tree=$(mktemp -d)
trap 'git worktree remove --force "$tree/t"; rm -rf "$tree"' EXIT
git worktree add -q --detach "$tree/t"
for sha in $(git rev-list --reverse "$1"); do
    git -C "$tree/t" checkout -q --detach "$sha"
    [ -f "$tree/t/package.blood" ] || continue
    (cd "$tree/t" && blood check >"$tree/log" 2>&1) || { echo "does not build: $(git log -1 --format='%h %s' "$sha")"; cat "$tree/log"; exit 1; }
done
echo "every commit in $1 builds"
