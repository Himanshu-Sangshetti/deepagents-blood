#!/bin/sh
# Install the pinned toolchain: Blood (.blood-version), Clang >= 16, uv. Safe to re-run.
set -eu
cd "$(dirname "$0")/.."

want=$(cat .blood-version)
export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"

clang_ok() {
    for c in clang clang-2[0-9] clang-1[6-9]; do
        if command -v "$c" >/dev/null 2>&1 && [ "$("$c" -dumpversion | cut -d. -f1)" -ge 16 ]; then return 0; fi
    done
    return 1
}

apt_install() {
    sudo=""
    [ "$(id -u)" = 0 ] || sudo=sudo
    $sudo apt-get update -qq
    $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$@" >/dev/null
}

if [ "$(uname -s)" = Linux ]; then
    need=""
    clang_ok || need="$need clang lld"
    command -v curl >/dev/null 2>&1 || need="$need curl ca-certificates"
    command -v git >/dev/null 2>&1 || need="$need git"
    command -v python3 >/dev/null 2>&1 || need="$need python3"
    [ -x /usr/bin/time ] || need="$need time"
    # shellcheck disable=SC2086
    [ -z "$need" ] || apt_install $need
fi

if [ "$(blood --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -1)" != "$want" ]; then
    curl -fsSL https://blood-lang.org/install.sh | sh -s -- --version "$want"
fi
command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh

if [ -d .git ]; then git config core.hooksPath .githooks; fi

# CI steps each start a fresh shell; hand them the PATH.
if [ -n "${ORIGIN_CI_PATH:-}" ]; then
    printf '%s\n%s\n' "$HOME/.blood/bin" "$HOME/.local/bin" >>"$ORIGIN_CI_PATH"
fi
blood --version
clang --version | head -1
