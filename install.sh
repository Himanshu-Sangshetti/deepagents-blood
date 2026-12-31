#!/bin/sh
# Install the standalone deepagents binary for this machine from a local or private artifact directory.
#
#   sh install.sh --release-dir ./dist [--prefix DIR]
#   sh install.sh --release-url URL [--version VER] [--prefix DIR]
#
# The artifact directory holds deepagents-VERSION-PLATFORM.tar.gz and SHA256SUMS (scripts/build_release.sh writes
# them). The tarball is checked against SHA256SUMS before anything is installed. The default prefix is
# $HOME/.local, so the binary goes to $HOME/.local/bin/deepagents.
set -eu

prefix="${HOME:-.}/.local"
release_dir=""
release_url="${DEEPAGENTS_RELEASE_URL:-https://github.com/himanshu-sangshetti/deepagents-blood/releases/latest/download}"
version=""
use_url=0

while [ $# -gt 0 ]; do
    case "$1" in
        --release-dir|--from) release_dir=$2; shift 2 ;;
        --release-url|--artifact) release_url=$2; use_url=1; shift 2 ;;
        --version) version=$2; shift 2 ;;
        --prefix) prefix=$2; shift 2 ;;
        -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "install.sh: unknown argument $1" >&2; exit 2 ;;
    esac
done

case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) platform=linux-x86_64 ;;
    Linux-aarch64|Linux-arm64) platform=linux-arm64 ;;
    Darwin-arm64) platform=macos-arm64 ;;
    *) echo "install.sh: no deepagents build for $(uname -s) $(uname -m)" >&2; exit 1 ;;
esac

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

fetch() {
    # fetch URL DEST
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 3 -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$2" "$1"
    else
        echo "install.sh: need curl or wget to download $1" >&2
        return 1
    fi
}

if [ -n "$release_dir" ]; then
    [ -d "$release_dir" ] || { echo "install.sh: no such artifact directory: $release_dir" >&2; exit 1; }
    cp "$release_dir/SHA256SUMS" "$work/SHA256SUMS"
    [ -f "$release_dir/VERSION" ] && cp "$release_dir/VERSION" "$work/VERSION"
    src_dir="$release_dir"
else
    use_url=1
fi

if [ "$use_url" = 1 ]; then
    fetch "$release_url/SHA256SUMS" "$work/SHA256SUMS" || exit 1
    fetch "$release_url/VERSION" "$work/VERSION" 2>/dev/null || true
fi

if [ -z "$version" ] && [ -s "$work/VERSION" ]; then
    version=$(tr -d ' \n\r' < "$work/VERSION")
fi

if [ -z "$version" ]; then
    # With no VERSION file, take the version when SHA256SUMS names exactly one build for this platform.
    matches=$(sed -n "s/.*  deepagents-\(.*\)-$platform\.tar\.gz\$/\1/p" "$work/SHA256SUMS")
    count=$(printf '%s\n' "$matches" | grep -c . || true)
    if [ "$count" = 1 ]; then
        version=$matches
    else
        echo "install.sh: pass --version (found $count builds for $platform in SHA256SUMS)" >&2
        exit 1
    fi
fi

case "$version" in
    ''|*[!a-zA-Z0-9._+-]*) echo "install.sh: invalid version" >&2; exit 1 ;;
esac
name="deepagents-$version-$platform"
file="$name.tar.gz"
expected=$(awk -v file="$file" '
    substr($0, 65) == "  " file { count++; digest = substr($0, 1, 64) }
    END {
        if (count != 1 || digest !~ /^[0-9a-fA-F]+$/) exit 1
        print tolower(digest)
    }
' "$work/SHA256SUMS") || { echo "install.sh: expected one SHA256SUMS entry for $file" >&2; exit 1; }

if [ "$use_url" = 1 ]; then
    fetch "$release_url/$file" "$work/$file" || exit 1
else
    [ -f "$src_dir/$file" ] || { echo "install.sh: no $file in $src_dir" >&2; exit 1; }
    cp "$src_dir/$file" "$work/$file"
fi

if command -v sha256sum >/dev/null 2>&1; then
    actual=$(sha256sum < "$work/$file")
elif command -v shasum >/dev/null 2>&1; then
    actual=$(shasum -a 256 < "$work/$file")
else
    echo "install.sh: need sha256sum or shasum to verify the download" >&2
    exit 1
fi
[ "${actual%% *}" = "$expected" ] || { echo "install.sh: checksum mismatch for $file" >&2; exit 1; }

mkdir -p "$work/unpack"
tar -xzf "$work/$file" -C "$work/unpack"
binary=$(find "$work/unpack" -type f -name deepagents | head -1)
[ -n "$binary" ] || { echo "install.sh: $file has no deepagents binary" >&2; exit 1; }

bindir="$prefix/bin"
mkdir -p "$bindir"
[ ! -d "$bindir/deepagents" ] || { echo "install.sh: $bindir/deepagents is a directory" >&2; exit 1; }
staged=$(mktemp "$bindir/deepagents.tmp.XXXXXXXX")
trap 'rm -f "$staged"; rm -rf "$work"' EXIT
install -m 755 "$binary" "$staged"
mv "$staged" "$bindir/deepagents"

echo "Installed deepagents $version ($platform) to $bindir/deepagents"
case ":${PATH:-}:" in
    *":$bindir:"*) ;;
    *) echo "Add $bindir to PATH: export PATH=\"$bindir:\$PATH\"" ;;
esac
