#!/usr/bin/env python3
"""Install the packaged binary into a clean environment, then run an agent with it.

    scripts/build_release.sh && python3 conformance/test_install.py

On Linux this runs in a clean ubuntu:24.04 Docker container that has no Blood, no Python and nothing from this
checkout; it installs from a mounted artifact directory and runs `deepagents run` against a scripted model on the
host. With --local it installs into a temporary prefix on this machine instead (for macOS, which has no Docker in
CI). It also checks that a tampered tarball is refused, and installs once over HTTP to test --release-url.
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
BINARY = [sys.executable]


def host_platform() -> str:
    machine = platform.machine().lower()
    if sys.platform.startswith("linux") and machine in ("x86_64", "amd64"):
        return "linux-x86_64"
    if sys.platform.startswith("linux") and machine in ("aarch64", "arm64"):
        return "linux-arm64"
    if sys.platform == "darwin" and machine == "arm64":
        return "macos-arm64"
    raise SystemExit(f"test_install: no release platform for {sys.platform} {machine}")


def version() -> str:
    for line in (REPO / "package.blood").read_text().splitlines():
        if "version:" in line and '"' in line:
            return line.split('"')[1]
    raise SystemExit("test_install: no version in package.blood")


class Model(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = json.dumps({
            "id": "installed", "object": "chat.completion", "created": 0, "model": "gpt-4.1-mini",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "installed-ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def start_model() -> tuple[http.server.HTTPServer, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def run_agent(binary: Path, port: int) -> str:
    with tempfile.TemporaryDirectory() as root:
        env = {**os.environ, "ROOT": root, "PROMPT": "say hi", "URL": f"http://127.0.0.1:{port}/v1/chat/completions"}
        got = subprocess.run([str(binary), "run"], env=env, capture_output=True, text=True, timeout=60)
    if got.returncode != 0 or got.stdout.strip() != "RESULT installed-ok":
        raise AssertionError(f"deepagents run: exit {got.returncode}, stdout {got.stdout!r}, stderr {got.stderr!r}")
    return got.stdout.strip()


def check(ok: bool, what: str) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        raise AssertionError(what)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", default=str(REPO / "dist"))
    parser.add_argument("--local", action="store_true", help="install on this machine instead of in Docker")
    args = parser.parse_args()
    dist = Path(args.dist).resolve()
    plat, ver = host_platform(), version()
    tarball = dist / f"deepagents-{ver}-{plat}.tar.gz"
    if not tarball.is_file() or not (dist / "SHA256SUMS").is_file():
        raise SystemExit(f"test_install: build first with scripts/build_release.sh (missing {tarball})")

    sums = (dist / "SHA256SUMS").read_text()
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    check(f"{digest}  {tarball.name}" in sums.splitlines(), f"SHA256SUMS lists {tarball.name} with its digest")

    server, port = start_model()
    try:
        if args.local:
            with tempfile.TemporaryDirectory() as prefix:
                got = subprocess.run(
                    ["sh", str(REPO / "install.sh"), "--release-dir", str(dist), "--prefix", prefix],
                    capture_output=True, text=True, check=True,
                )
                binary = Path(prefix, "bin", "deepagents")
                check(binary.is_file() and os.access(binary, os.X_OK), f"install.sh put {binary} in place")
                check(binary.read_bytes() == subprocess.run(
                    ["tar", "-xzOf", str(tarball), f"deepagents-{ver}-{plat}/deepagents"], capture_output=True,
                    check=True).stdout, "installed binary matches the tarball")
                got_out = run_agent(binary, port)
                check(got_out == "RESULT installed-ok", "installed binary answered through the model")
        else:
            if shutil.which("docker") is None:
                raise SystemExit("test_install: Docker is needed unless --local is passed")
            # A clean Ubuntu 24.04 userland: no Blood, no Python, no checkout. The artifact directory and install.sh
            # are mounted read-only; the model runs on this machine and the container shares its network.
            script = (
                "set -eu\n"
                "test ! -e /repo/package.blood\n"
                "sh /install.sh --release-dir /dist --prefix /opt/deepagents\n"
                "test -x /opt/deepagents/bin/deepagents\n"
                "out=$(ROOT=/tmp/work-work PROMPT='say hi' URL=\"" + f"http://127.0.0.1:{port}/v1/chat/completions" + "\" "
                "/opt/deepagents/bin/deepagents run)\n"
                "echo \"$out\"\n"
                "test \"$out\" = 'RESULT installed-ok'\n"
            )
            with tempfile.TemporaryDirectory() as work:
                os.makedirs(Path(work, "work"))
                got = subprocess.run(
                    [
                        "docker", "run", "--rm", "--network", "host",
                        "-v", f"{dist}:/dist:ro", "-v", f"{REPO / 'install.sh'}:/install.sh:ro",
                        "-v", f"{work}/work:/tmp/work-work",
                        "ubuntu:24.04", "sh", "-c", script,
                    ],
                    capture_output=True, text=True, timeout=600,
                )
            if got.returncode != 0:
                print(got.stdout)
                print(got.stderr, file=sys.stderr)
            check(got.returncode == 0, "clean ubuntu:24.04 container: install.sh then deepagents run")
            print("     container output: " + got.stdout.strip().replace("\n", " | "))

        # A tampered tarball must be refused before anything is installed.
        with tempfile.TemporaryDirectory() as bad:
            shutil.copy(dist / "SHA256SUMS", Path(bad, "SHA256SUMS"))
            shutil.copy(tarball, Path(bad, tarball.name))
            with open(Path(bad, tarball.name), "ab") as f:
                f.write(b"x")
            refused = subprocess.run(
                ["sh", str(REPO / "install.sh"), "--release-dir", bad, "--prefix", str(Path(bad, "prefix"))],
                capture_output=True, text=True,
            )
            check(refused.returncode != 0 and not Path(bad, "prefix", "bin", "deepagents").exists(),
                  "tampered tarball is refused")

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            target = source / "prefix" / "bin" / "deepagents"
            shutil.copy(tarball, source / tarball.name)
            other = source / f"other {tarball.name}"
            other.write_bytes(b"not the archive")
            unrelated = hashlib.sha256(other.read_bytes()).hexdigest()
            command = ["sh", str(REPO / "install.sh"), "--release-dir", tmp, "--version", ver,
                       "--prefix", str(source / "prefix")]
            entry = f"{digest}  {tarball.name}\n"
            for manifest, reason in [
                (f"{unrelated}  {other}\n", "a different path ending in the archive name"),
                (entry * 2, "duplicate archive entries"),
            ]:
                (source / "SHA256SUMS").write_text(manifest)
                refused = subprocess.run(command, capture_output=True, text=True)
                check(refused.returncode != 0 and not target.exists(), f"installer refuses {reason}")

            (source / "SHA256SUMS").write_text(entry)
            target.mkdir(parents=True)
            refused = subprocess.run(command, capture_output=True, text=True)
            check(refused.returncode != 0 and target.is_dir() and not list(target.iterdir())
                  and list(target.parent.iterdir()) == [target], "directory destination is refused without leftovers")

        # The URL path, served over HTTP by a local server.
        class Files(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a: object, **kw: object) -> None:
                super().__init__(*a, directory=str(dist), **kw)

            def log_message(self, *args: object) -> None:
                pass

        files = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
        threading.Thread(target=files.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as prefix:
                made = subprocess.run(
                    ["sh", str(REPO / "install.sh"), "--release-url", f"http://127.0.0.1:{files.server_address[1]}",
                     "--prefix", prefix],
                    capture_output=True, text=True,
                )
                if made.returncode != 0:
                    print(made.stdout, made.stderr, file=sys.stderr)
                binary = Path(prefix, "bin", "deepagents")
                check(made.returncode == 0 and binary.is_file(), "install.sh from --release-url over HTTP")
                check(run_agent(binary, port) == "RESULT installed-ok", "binary installed over HTTP runs")
        finally:
            files.shutdown()
    finally:
        server.shutdown()
    print("install: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
