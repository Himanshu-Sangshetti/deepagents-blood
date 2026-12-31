#!/bin/sh
# Install the pinned toolchain: Blood (.blood-version, .blood-checksums), Clang >= 16, uv, and on Linux the headers of
# FFmpeg and libjpeg. Safe to re-run.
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
    python3 -c 'import ensurepip' >/dev/null 2>&1 || need="$need python3-venv"
    command -v rg >/dev/null 2>&1 || need="$need ripgrep"
    [ -x /usr/bin/time ] || need="$need time"
    # Headers to build video reading in, and with them the libraries it loads. Without them the build leaves it out.
    for header in libavformat/avformat.h libavcodec/avcodec.h libswscale/swscale.h jpeglib.h; do
        echo "#include <stdio.h>
#include <$header>" | cc -E -x c - >/dev/null 2>&1 || video=1
    done
    [ -z "${video:-}" ] || need="$need libavformat-dev libavcodec-dev libavutil-dev libswscale-dev libjpeg-dev"
    # shellcheck disable=SC2086
    [ -z "$need" ] || apt_install $need
    # The sanitizers `fuzz_video.py` runs the decoder under come with a package of their own.
    if ! echo "int main(void) { return 0; }" | clang -fsanitize=address,undefined -x c - -o /dev/null 2>/dev/null; then
        apt_install "libclang-rt-$(clang -dumpversion | cut -d. -f1)-dev"
    fi
fi

if [ "$(blood --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -1)" != "$want" ]; then
    case "$(uname -sm)" in
        "Linux x86_64") host=linux-x86_64 ;;
        "Linux aarch64") host=linux-arm64 ;;
        "Darwin arm64") host=macos-arm64 ;;
        *) echo "setup: Blood has no build for $(uname -sm)" >&2; exit 1 ;;
    esac
    # The installer checks the archive against .blood-checksums, not against whatever the release says today.
    tmp=$(mktemp -d)
    archive="blood-$want-$host.tar.gz"
    curl -fsSL --retry 3 -o "$tmp/$archive" "https://github.com/anomalyco/blood/releases/download/v$want/$archive"
    curl -fsSL --retry 3 -o "$tmp/install.sh" https://blood-lang.org/install.sh
    sh "$tmp/install.sh" --version "$want" --archive "$tmp/$archive" --checksums "$PWD/.blood-checksums"
    rm -rf "$tmp"
fi
command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh

if [ -d .git ]; then git config core.hooksPath .githooks; fi

# CI steps each start a fresh shell; hand them the PATH.
if [ -n "${ORIGIN_CI_PATH:-}" ]; then
    printf '%s\n%s\n' "$HOME/.blood/bin" "$HOME/.local/bin" >>"$ORIGIN_CI_PATH"
fi
blood --version
clang --version | head -1
