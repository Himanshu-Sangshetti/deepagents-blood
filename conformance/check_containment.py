"""Links whose target Blood cannot read back must not lead the disk backend outside its root."""

import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "conformance/shim"))
os.environ.setdefault("DEEPAGENTS_BLOOD", str(REPO / "deepagents"))

from deepagents.backends.filesystem import FilesystemBackend

with tempfile.TemporaryDirectory() as tmp:
    base = os.fsencode(tmp)
    outside = os.path.join(base, b"\xfe")
    os.mkdir(outside)
    Path(os.fsdecode(outside), "s").write_text("MARKER\n")
    root = Path(tmp, "root")
    root.mkdir()
    os.symlink(os.path.join(outside, b"s"), os.fsencode(root / "file"))
    os.symlink(outside, os.fsencode(root / "dir"))
    backend = FilesystemBackend(root_dir=root, virtual_mode=True)
    backend._ripgrep_search = lambda *args: (None, False)

    assert backend.ls("/").entries == [], backend.ls("/")
    assert backend.glob("**/*", "/").matches == [], backend.glob("**/*", "/")
    assert backend.grep("MARKER", "/").matches == [], backend.grep("MARKER", "/")
    for answer in (lambda: backend.read("/file"), lambda: backend.write("/dir/new", "x")):
        try:
            got = answer()
        except ValueError:
            continue
        assert got.error, got
    assert not Path(os.fsdecode(outside), "new").exists()

print("containment: ok")
