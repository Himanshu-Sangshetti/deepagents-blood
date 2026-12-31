#!/usr/bin/env python3
"""The wheel replaces upstream's `deepagents`: `pip install` it into a clean environment and run an application there.

    .venv/bin/python conformance/check_wheel.py [WHEEL]

Without WHEEL one is built from ./deepagents. The application must see, and send the fake model, exactly what it does
on upstream. Downloads the dependencies, pinned to upstream's lock.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
APP = REPO / "conformance/wheel_app.py"


def run(*command: object, env: dict[str, str]) -> str:
    done = subprocess.run([str(part) for part in command], env=env, capture_output=True, text=True, timeout=600, cwd=env["HOME"])
    if done.returncode:
        sys.exit(f"check_wheel: {' '.join(map(str, command))}\n{done.stdout}{done.stderr}")
    return done.stdout


def check_metadata(wheel: Path) -> None:
    project = tomllib.loads((UPSTREAM / "pyproject.toml").read_text())["project"]
    with zipfile.ZipFile(wheel) as archive:
        name = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        metadata = Parser().parsestr(archive.read(name).decode())
    expected = list(project["dependencies"])
    for extra, requirements in project["optional-dependencies"].items():
        expected += [f'{requirement}; extra == "{extra}"' for requirement in requirements]
    got = {
        "Name": metadata["Name"],
        "Version": metadata["Version"],
        "Requires-Python": metadata["Requires-Python"],
        "Requires-Dist": sorted(metadata.get_all("Requires-Dist")),
        "Provides-Extra": sorted(metadata.get_all("Provides-Extra")),
    }
    want = {
        "Name": project["name"],
        "Version": f"{project['version']}+blood",
        "Requires-Python": project["requires-python"],
        "Requires-Dist": sorted(expected),
        "Provides-Extra": sorted(project["optional-dependencies"]),
    }
    if got != want:
        sys.exit(f"check_wheel: the metadata differs from upstream's\n{got}\n{want}")


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder)
        # Nothing of this machine's may stand in for what the wheel has to bring.
        env = {"HOME": folder, "PATH": "/usr/bin:/bin", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_CACHE_DIR": str(Path.home() / ".cache/pip")}
        env |= {name: os.environ[name] for name in ("PIP_INDEX_URL", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY") if name in os.environ}
        if len(sys.argv) > 1:
            wheel = Path(sys.argv[1]).resolve()
        else:
            built = subprocess.run(
                [sys.executable, REPO / "scripts/build_wheel.py", "--out", scratch], capture_output=True, text=True, check=True
            )
            wheel = Path(built.stdout.strip())
        check_metadata(wheel)

        # The lock names every version the suite passes with; pip takes no extras in constraints.
        constraints = scratch / "constraints.txt"
        locked = (REPO / ".upstream/requirements.txt").read_text()
        constraints.write_text(re.sub(r"^([A-Za-z0-9_.-]+)\[[^\]]*\]", r"\1", locked, flags=re.M))
        venv = scratch / "venv"
        run(sys.executable, "-m", "venv", venv, env=env)
        python = venv / "bin/python"
        # With `video`, which upstream has in .venv and which changes the tools the model is offered.
        run(python, "-m", "pip", "install", "-q", "-c", constraints, f"{wheel}[video]", "langchain-openai", env=env)
        run(python, "-m", "pip", "check", env=env)

        # Every name upstream's packages export is there, and none is a stand-in.
        probe = (
            "import importlib, deepagents\n"
            "from deepagents import _blood, _stubs\n"
            "assert _blood.BINARY == _blood._BUNDLED and 'site-packages' in deepagents.__file__, deepagents.__file__\n"
            "for name in ('deepagents', 'deepagents.backends', 'deepagents.middleware', 'deepagents.profiles'):\n"
            "    module = importlib.import_module(name)\n"
            "    print(name, sorted(module.__all__), sorted(n for n in module.__all__ if isinstance(getattr(module, n), _stubs._Missing)))\n"
            "assert importlib.util.find_spec('deepagents.no_such_module') is None\n"
        )
        lines = run(python, "-I", "-c", probe, env=env).splitlines()
        for line, path in zip(lines, ("__init__.py", "backends/__init__.py", "middleware/__init__.py", "profiles/__init__.py"), strict=True):
            exported = re.search(r"__all__ = (\[.*?\])", (UPSTREAM / "deepagents" / path).read_text(), re.S)[1]
            names = sorted(re.findall(r'"(\w+)"', exported))
            # TaskEvent, what an async subagent's notifier takes, is not ported.
            stubs = ["TaskEvent"] if path.startswith("middleware") else []
            if line.split(" ", 1)[1] != f"{names} {stubs}":
                sys.exit(f"check_wheel: the public names differ from upstream's\n{line}\n{names}")

        ours = json.loads(run(python, "-I", APP, env=env))
        theirs = json.loads(run(REPO / ".venv/bin/python", APP, env=env | {"PYTHONPATH": str(UPSTREAM)}))
        different = [key for key in theirs if ours[key] != theirs[key]]
        if different:
            for key in different:
                print(f"--- {key}\nupstream: {json.dumps(theirs[key])[:3000]}\nwheel:    {json.dumps(ours[key])[:3000]}")
            sys.exit(f"check_wheel: the application differs from upstream in {', '.join(different)}")
        print(f"check_wheel: ok, {wheel.name}, {len(ours['requests'])} model requests as upstream sends them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
