#!/usr/bin/env python3
"""Put the Python surface in conformance/shim and a compiled Blood binary into a wheel that replaces `deepagents`.

    build_wheel.py [--binary PATH] [--out DIR]

The wheel is named for the binary's architecture and the oldest system it runs on: the newest glibc symbol version on
Linux, the deployment target on macOS. scripts/build_wheels.sh builds the Linux binary where glibc is old. Needs only the standard library.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "conformance/shim/deepagents"

# Upstream's libs/deepagents/pyproject.toml at the pinned commit; conformance/check_wheel.py compares them.
REQUIRES_PYTHON = ">=3.11,<4.0"
DEPENDENCIES = [
    "langchain>=1.7.1,<2.0.0",
    "langchain-core>=1.9.8,<2.0.0",
    "langchain-anthropic>=1.9.3,<2.0.0",
    "langchain-google-genai>=4.4.3,<5.0.0",
    "langgraph>=1.3.6,<2.0.0",
    "langsmith>=0.18.3",
    "packaging>=23.2",
    "wcmatch>=13.0",
    "bracex>=3.2.3",
]
EXTRAS = {
    "aws": ["langchain-aws>=1.10.4,<2.0.0"],
    "quickjs": ["langchain-quickjs>=0.4.3"],
    "video": ["av>=18.0.0", "pillow>=12.3.0"],
}
DESCRIPTION = """\
# deepagents (Blood build)

A drop-in build of [langchain-ai/deepagents](https://github.com/langchain-ai/deepagents): the same import name and
dependencies, with the behaviour in a compiled Blood binary. It is not published by LangChain. docs/COMPONENTS.md in
the source repository lists what is not ported.
"""


def version() -> str:
    """Upstream's version, which every specifier on `deepagents` accepts, told apart from PyPI's build by the suffix."""
    source = (REPO / "src/_version.blood").read_text()
    return re.search(r'__version__: str = "([^"]+)"', source)[1] + "+blood"


def platform_tag(binary: bytes) -> str:
    if binary[:4] == b"\xcf\xfa\xed\xfe":
        return macos_tag(binary)
    elf_machines = {62: "x86_64", 183: "aarch64"}
    machine = elf_machines.get(int.from_bytes(binary[18:20], "little")) if binary[:4] == b"\x7fELF" else None
    if machine is None:
        sys.exit("build_wheel: the binary is not an x86_64 or aarch64 ELF or Mach-O file")
    glibc = max(int(minor) for minor in re.findall(rb"GLIBC_2\.(\d+)", binary))
    return f"manylinux_2_{glibc}_{machine}"


def macos_tag(binary: bytes) -> str:
    mach_machines = {0x01000007: "x86_64", 0x0100000C: "arm64"}
    machine = mach_machines.get(int.from_bytes(binary[4:8], "little"))
    at = 32
    for _ in range(int.from_bytes(binary[16:20], "little")):
        command, size = (int.from_bytes(binary[at + i : at + i + 4], "little") for i in (0, 4))
        if command == 0x32 and machine is not None:  # LC_BUILD_VERSION
            major = int.from_bytes(binary[at + 14 : at + 16], "little")
            return f"macosx_{major}_0_{machine}"
        at += size
    sys.exit("build_wheel: the Mach-O binary has no known architecture and deployment target")


def metadata() -> str:
    lines = [
        "Metadata-Version: 2.4",
        "Name: deepagents",
        f"Version: {version()}",
        "Summary: Production-ready, extensible agent harness, with its behaviour compiled from Blood.",
        "License-Expression: MIT",
        f"Requires-Python: {REQUIRES_PYTHON}",
        "Classifier: Private :: Do Not Upload",
        *(f"Requires-Dist: {requirement}" for requirement in DEPENDENCIES),
    ]
    for extra, requirements in EXTRAS.items():
        lines.append(f"Provides-Extra: {extra}")
        lines += [f'Requires-Dist: {requirement}; extra == "{extra}"' for requirement in requirements]
    return "\n".join([*lines, "Description-Content-Type: text/markdown", "", DESCRIPTION])


def licenses() -> dict[str, bytes]:
    """The repository's, and those of what `blood build` links into the binary."""
    toolchain = Path.home() / ".blood/toolchains" / f"v{(REPO / '.blood-version').read_text().strip()}"
    found = {"LICENSE": REPO / "LICENSE"}
    found |= {f"blood/{name}": toolchain / name for name in ("LICENSE", "THIRD-PARTY-NOTICES.md", "UNICODE-LICENSE.txt")}
    return {name: path.read_bytes() for name, path in found.items()}


def files(binary: bytes) -> list[tuple[str, bytes, int]]:
    sources = sorted([*PACKAGE.rglob("*.py"), PACKAGE / "py.typed"])
    out = [(f"deepagents/{path.relative_to(PACKAGE).as_posix()}", path.read_bytes(), 0o644) for path in sources]
    out.append(("deepagents/_bin/deepagents", binary, 0o755))
    return out


def build(binary_path: Path, out: Path) -> Path:
    binary = binary_path.read_bytes()
    tag = f"py3-none-{platform_tag(binary)}"
    info = f"deepagents-{version()}.dist-info"
    wheel = f"Wheel-Version: 1.0\nGenerator: scripts/build_wheel.py\nRoot-Is-Purelib: false\nTag: {tag}\n"
    entries = files(binary)
    entries += [(f"{info}/METADATA", metadata().encode(), 0o644), (f"{info}/WHEEL", wheel.encode(), 0o644)]
    entries += [(f"{info}/licenses/{name}", text, 0o644) for name, text in licenses().items()]
    record = "".join(
        f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}\n"
        for name, data, _ in entries
    )
    entries.append((f"{info}/RECORD", f"{record}{info}/RECORD,,\n".encode(), 0o644))
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"deepagents-{version()}-{tag}.whl"
    partial = target.with_suffix(".partial")
    with zipfile.ZipFile(partial, "w") as archive:
        for name, data, mode in entries:
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.external_attr = (0o100000 | mode) << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(member, data)
    os.replace(partial, target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--binary", type=Path, default=REPO / "deepagents")
    parser.add_argument("--out", type=Path, default=REPO / "dist")
    args = parser.parse_args()
    print(build(args.binary, args.out))


if __name__ == "__main__":
    main()
