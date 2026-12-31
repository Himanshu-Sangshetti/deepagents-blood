#!/bin/sh
# Build the standalone `deepagents` binary for this host and package it with a checksum list.
#
#   scripts/build_release.sh [--out DIR] [--binary PATH] [--platform NAME] [--version VER]
#
# Writes DIR/deepagents-VERSION-PLATFORM.tar.gz, DIR/SHA256SUMS and DIR/VERSION. One tarball per platform; run it on
# each platform that has a release. Nothing is uploaded or published.
set -eu
cd "$(dirname "$0")/.."

out=dist
binary=""
platform=""
version=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out) out=$2; shift 2 ;;
        --binary) binary=$2; shift 2 ;;
        --platform) platform=$2; shift 2 ;;
        --version) version=$2; shift 2 ;;
        -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "build_release: unknown argument $1" >&2; exit 2 ;;
    esac
done

if [ -z "$version" ]; then
    version=$(sed -n 's/.*version:[[:space:]]*"\([^"]*\)".*/\1/p' package.blood | head -1)
fi
[ -n "$version" ] || { echo "build_release: cannot read the version from package.blood" >&2; exit 1; }

if [ -z "$platform" ]; then
    case "$(uname -sm)" in
        "Linux x86_64") platform=linux-x86_64 ;;
        "Linux aarch64"|"Linux arm64") platform=linux-arm64 ;;
        "Darwin arm64") platform=macos-arm64 ;;
        *) echo "build_release: no platform name for $(uname -sm); pass --platform NAME" >&2; exit 1 ;;
    esac
fi

export PATH="$HOME/.blood/bin:$HOME/.local/bin:$PATH"
mkdir -p "$out"
out=$(cd "$out" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

if [ -z "$binary" ]; then
    [ "$(blood --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -1)" = "$(cat .blood-version)" ] ||
        { echo "build_release: this is not Blood $(cat .blood-version); run scripts/setup.sh" >&2; exit 1; }
    binary="$work/deepagents"
    case "$(uname -s)" in
        Linux) BLOOD_NO_RELR=1 blood build --release -o "$binary" ;;
        *) blood build --release -o "$binary" ;;
    esac
fi
[ -x "$binary" ] || { echo "build_release: no executable binary at $binary" >&2; exit 1; }

name="deepagents-$version-$platform"
stage="$work/$name"
mkdir -p "$stage"
cp "$binary" "$stage/deepagents"
chmod 755 "$stage/deepagents"
cp LICENSE README.md "$stage/"
archive="$out/$name.tar.gz"
COPYFILE_DISABLE=1 tar -C "$work" -czf "$archive" "$name"
printf '%s\n' "$version" > "$out/VERSION"

(
    cd "$out"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum ./*.tar.gz | sed 's| \./| |' > SHA256SUMS
    else
        shasum -a 256 ./*.tar.gz | sed 's| \./| |' > SHA256SUMS
    fi
)

ls -l "$archive"
cat "$out/SHA256SUMS"
