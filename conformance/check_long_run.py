#!/usr/bin/env python3
"""`deepagents run` over many turns: every request holds the whole conversation, in order."""

import os
import subprocess
import tempfile
from pathlib import Path

from fake_model import server

REPO = Path(__file__).resolve().parent.parent
TURNS = 150


def main() -> None:
    model = server.start(script={"do the task": [[("ls", {"path": f"/\"{i}\""})] for i in range(TURNS)]})
    with tempfile.TemporaryDirectory() as root:
        env = {"ROOT": root, "URL": f"{model.url}/chat/completions", "TOOLS_FILE": str(REPO / "assets/tools_default.json")}
        done = subprocess.run([REPO / "deepagents", "run"], env={**os.environ, **env}, capture_output=True, text=True, check=True)
    assert done.stdout == "RESULT finished\n", done.stdout
    assert len(model.log) == TURNS + 1, len(model.log)
    replies = [entry["completion"]["choices"][0]["message"] for entry in model.log]
    for turn, entry in enumerate(model.log):
        user, *rest = entry["messages"]
        assert user == {"role": "user", "content": "do the task"}
        assert rest[::2] == [{k: reply[k] for k in ("role", "content", "tool_calls")} for reply in replies[:turn]], turn
        assert [m["tool_call_id"] for m in rest[1::2]] == [reply["tool_calls"][0]["id"] for reply in replies[:turn]], turn
    print("long-run: ok")


if __name__ == "__main__":
    main()
