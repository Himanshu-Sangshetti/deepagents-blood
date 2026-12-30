#!/usr/bin/env python3
"""Scripted end-to-end checks: what the model sees from Blood must equal what it saw from Python.

    run.py            the gate: the Blood binary against golden.json, then the end-to-end tasks it can do
    run.py --record   re-record golden.json with upstream Python (needs the conformance venv)

    run.py --compare [NAME]                      set up both sides, run every end-to-end task on both and write
                                                 results/NAME.json (raw) and results/NAME.md (the report)
    run.py --compare NAME --live --allow-spend   the same with a real model; see docs/E2E.md
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GOLDEN = HERE / "golden.json"
sys.path.insert(0, str(REPO / "conformance"))

import e2e  # noqa: E402
import live  # noqa: E402
from fake_model import server  # noqa: E402

SEED = {"a.txt": "one\ntwo needle\nthree\nfour\n", "sub/b.txt": "needle\n", "sub/c.md": "none\n"}


def run_python(root: str, url: str, stream: bool) -> None:
    from deepagents import create_deep_agent
    from deepagents.backends import FilesystemBackend
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(model="gpt-4.1-mini", base_url=url, api_key="fake", streaming=stream, max_retries=0)
    agent = create_deep_agent(model=model, backend=FilesystemBackend(root_dir=root, virtual_mode=True))
    agent.invoke({"messages": [{"role": "user", "content": "do the task"}]})


def run_blood(root: str, url: str, stream: bool) -> None:
    env = {
        **os.environ,
        "ROOT": root,
        "URL": f"{url}/chat/completions",
        "STREAM": "1" if stream else "0",
        "TOOLS_FILE": str(REPO / "assets/tools_default.json"),
        "PROMPT": "do the task",
    }
    subprocess.run([str(REPO / "deepagents"), "run"], env=env, check=True, stdout=subprocess.DEVNULL, timeout=60)


def observe(runner, scenario: str, stream: bool) -> dict:
    """Tool results in the last request of each conversation, plus the files left on disk."""
    model = server.start(scenario)
    with tempfile.TemporaryDirectory() as root:
        for name, text in SEED.items():
            path = Path(root, name)
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        try:
            runner(root, model.url, stream)
        finally:
            model.shutdown()
        files = {str(p.relative_to(root)): p.read_text() for p in sorted(Path(root).rglob("*")) if p.is_file()}
    finals: dict[str, list[str]] = {}
    for entry in model.log:
        user = next(m["content"] for m in entry["messages"] if m["role"] == "user")
        results = [m["content"] for m in entry["messages"] if m["role"] == "tool"]
        if len(results) >= len(finals.get(user, [])):
            finals[user] = results
    return {"requests": len(model.log), "tool_results": dict(sorted(finals.items())), "files": files}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--compare", nargs="?", const=e2e.BASELINE.stem, metavar="NAME")
    parser.add_argument("--repeat", type=int, default=3, help="runs of each task on each side")
    parser.add_argument("--task", action="append", default=[], help="only this task; may be repeated")
    parser.add_argument("--live", action="store_true")
    parser.add_argument(live.FLAG, action="store_true")
    args = parser.parse_args()
    if args.live and not args.compare:
        parser.error("--live needs --compare NAME")
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    if args.compare:
        provider = live.from_env(args.allow_spend) if args.live else None
        return e2e.compare(args.compare, args.repeat, args.task, provider)
    scenarios = [*server.SCENARIOS, "parallel"]
    if args.record:
        golden = {name: observe(run_python, name, stream=False) for name in scenarios}
        GOLDEN.write_text(json.dumps(golden, indent=2, ensure_ascii=False) + "\n")
        return 0
    golden = json.loads(GOLDEN.read_text())
    failed = 0
    for name in scenarios:
        for stream in (False, True):
            got = observe(run_blood, name, stream)
            ok = got == golden[name]
            failed += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name}{' (stream)' if stream else ''}")
            if not ok:
                print(f"  want {json.dumps(golden[name])}\n  got  {json.dumps(got)}")
    return int(e2e.gate() or failed > 0)


if __name__ == "__main__":
    sys.exit(main())
