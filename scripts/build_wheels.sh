#!/bin/sh
# Release wheels for Linux, into dist/: the binary is built on glibc 2.34 for any CPU of the architecture, then the
# wheel is installed into clean environments on Python 3.11 and 3.13 there and runs conformance/wheel_app.py.
#
#   scripts/build_wheels.sh [x86_64|aarch64]...
#
# Needs Docker. The other architecture than this machine's also needs emulation:
#   docker run --privileged --rm tonistiigi/binfmt --install arm64
set -eu
cd "$(dirname "$0")/.."
[ $# -gt 0 ] || set -- x86_64 aarch64
mkdir -p dist
source=$(mktemp -d)
trap 'rm -rf "$source"' EXIT
git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf "$source/source.tar"

for arch in "$@"; do
    case "$arch" in
        x86_64) docker_platform=linux/amd64 ;;
        aarch64) docker_platform=linux/arm64 ;;
        *) echo "build_wheels: no wheel for $arch" >&2; exit 1 ;;
    esac
    docker run --rm --platform "$docker_platform" -v "$source:/source:ro" -v "$PWD/dist:/dist" \
        -e OWNER="$(id -u):$(id -g)" "quay.io/pypa/manylinux_2_34_$arch" sh -euc '
        dnf install -y -q epel-release >/dev/null
        dnf install -y -q clang lld ripgrep time git >/dev/null
        mkdir /work && cd /work && tar -xf /source/source.tar
        scripts/setup.sh
        export PATH="$HOME/.blood/bin:$PATH"
        BLOOD_CPU=generic BLOOD_NO_RELR=1 blood build -o /tmp/deepagents
        wheel=$(/opt/python/cp312-cp312/bin/python scripts/build_wheel.py --binary /tmp/deepagents --out /tmp/wheel)
        for python in cp311-cp311 cp313-cp313; do
            /opt/python/$python/bin/python -m venv /tmp/$python
            /tmp/$python/bin/pip install -q "$wheel" "langchain-openai>=1.8.11,<2.0.0"
            /tmp/$python/bin/pip check
            /tmp/$python/bin/python -I conformance/wheel_app.py >/tmp/$python.json
            echo "build_wheels: the app ran on $python"
        done
        cp "$wheel" /dist/
        chown "$OWNER" "/dist/$(basename "$wheel")"
    '
done
ls -l dist/*.whl
