#!/bin/sh
# Print the commit range a CI run adds: BASE..HEAD of a pull request, or what a push added to main.
set -eu
if git rev-parse -q --verify 'HEAD^2' >/dev/null; then
    echo "HEAD^1..HEAD^2"
elif [ -n "${BEFORE:-}" ] && git cat-file -e "$BEFORE^{commit}" 2>/dev/null; then
    echo "$BEFORE..HEAD"
else
    echo "HEAD~1..HEAD"
fi
