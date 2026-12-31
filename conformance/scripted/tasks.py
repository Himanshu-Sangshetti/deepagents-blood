"""The end-to-end tasks: what to do, what it needs, how a scripted model does it, and how to tell it was done.

A check returns the names of the conditions that do not hold. It looks at files, processes, tool servers and what
was sent to the model, never at how an answer is worded, so it works with a scripted and with a real model. `wrong`
holds outcomes that look close to right; the runner proves that the check rejects each of them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from sides import Outcome

EVALS = "libs/evals/tests/evals"
INTEGRATION = "libs/deepagents/tests/integration_tests"
Check = Callable[[Outcome], dict[str, bool]]
Change = Callable[[Outcome], None]


@dataclass
class Task:
    name: str
    source: str
    processes: list[list[dict]]
    script: dict[str, list]
    check: Check
    wrong: dict[str, Change]
    may_change: tuple[str, ...]
    files: dict[str, str] = field(default_factory=dict)
    needs: tuple[str, ...] = ()
    settings: dict = field(default_factory=dict)
    note: str = ""
    timed: bool = False
    delay: float = 0.0


def declared(path: str, patterns: tuple[str, ...]) -> bool:
    return any(path == pattern or (pattern.endswith("/") and path.startswith(pattern)) for pattern in patterns)


def changes_declared(task: Task, files: dict[str, str]) -> bool:
    for name in set(task.files) | set(files):
        if task.files.get(name) == files.get(name):
            continue
        if not declared(name, task.may_change):
            return False
    return True


def failed(task: Task, outcome: Outcome) -> list[str]:
    try:
        conditions = task.check(outcome)
    except (IndexError, KeyError) as error:
        return [f"nothing to check: {error!r}"]
    conditions["files change only where declared"] = changes_declared(task, outcome.files) and all(
        changes_declared(task, step.files) for step in outcome.steps
    )
    conditions["no process left behind"] = not outcome.leftovers
    conditions["no agent error"] = not outcome.errors
    return [name for name, holds in conditions.items() if not holds]


def text_of(content: object) -> str:
    if isinstance(content, list):
        return "".join(block.get("text", "") for block in content)
    return str(content or "")


def messages(outcome: Outcome, role: str) -> list[str]:
    return [text_of(m["content"]) for request in outcome.requests for m in request["messages"] if m["role"] == role]


def batches(outcome: Outcome) -> list[list[dict]]:
    """Every distinct assistant message that calls tools, as the calls' functions."""
    found = {}
    for request in outcome.requests:
        for message in request["messages"]:
            if calls := message.get("tool_calls"):
                found[calls[0]["id"]] = [call["function"] for call in calls]
    return list(found.values())


def called(outcome: Outcome, name: str) -> int:
    return sum(call["name"] == name for batch in batches(outcome) for call in batch)


def calls_with_args(outcome: Outcome) -> list[tuple[str, dict]]:
    found = []
    for request in outcome.requests:
        for message in request["messages"]:
            for call in message.get("tool_calls") or []:
                try:
                    arguments = json.loads(call["function"].get("arguments") or "{}")
                except (TypeError, json.JSONDecodeError):
                    arguments = {}
                found.append((call["function"]["name"], arguments if isinstance(arguments, dict) else {}))
    return found


def system_has(outcome: Outcome, *parts: str) -> bool:
    system = "\n".join(text_of(m["content"]) for m in outcome.requests[0]["messages"] if m["role"] == "system")
    return all(part in system for part in parts)


def put(name: str, text: str) -> Change:
    return lambda outcome: outcome.files.update({name: text})


def remove(name: str) -> Change:
    return lambda outcome: outcome.files.pop(name, None)


def leave_process(outcome: Outcome) -> None:
    outcome.leftovers.append("sleep 300")


def strip_system(outcome: Outcome) -> None:
    for request in outcome.requests:
        request["messages"] = [m for m in request["messages"] if m["role"] != "system"]


def write(path: str, content: str) -> tuple[str, dict]:
    return "write_file", {"file_path": path, "content": content}


def read(path: str, **window: int) -> tuple[str, dict]:
    return "read_file", {"file_path": path, **window}


def edit(path: str, old: str, new: str, **options: bool) -> tuple[str, dict]:
    return "edit_file", {"file_path": path, "old_string": old, "new_string": new, **options}


def delegate(description: str) -> tuple[str, dict]:
    return "task", {"description": description, "subagent_type": "general-purpose"}


def exact(want: dict[str, str]) -> Check:
    return lambda outcome: {f"{name} is right": outcome.files.get(name) == text for name, text in want.items()}


def line_is(name: str, want: str) -> Check:
    return lambda outcome: {f"{name} is right": outcome.files.get(name, "").strip() == want}


PORTS = {
    "app/config.py": 'HOST = "0.0.0.0"\nPORT = 8000\n',
    "app/server.py": "from app.config import HOST\n\nserve(HOST, port=8000)\n",
    "README.md": "# Service\n\nOpen http://localhost:8000.\nThe health check is http://localhost:8000/health.\n",
    "CHANGELOG.md": "- 1.2: first release on a fixed port\n",
}
MOVE = "The service moves from port 8000 to port 9090. Update /app/config.py, /app/server.py and /README.md, and change nothing else."

RENAME = "Search for every use of the function fetch_user in the Python files under /src and rename it to load_user. Leave /docs alone."
SOURCES = {
    "src/users.py": "def fetch_user(id):\n    return DB[id]\n",
    "src/api/routes.py": "from users import fetch_user\n\ndef show(id):\n    return fetch_user(id)\n",
    "src/api/health.py": "def ok():\n    return True\n",
    "docs/history.md": "fetch_user was added in 1.0.\n",
}

TODO = "Find the TODO comment about a cache under /src and mark it as done by changing its word TODO to DONE. Leave every other TODO as it is."
TODOS = {
    "src/app.py": "x = 1\n# TODO: add a cache layer here\ny = 2\n# TODO: remove y\n",
    "src/util.py": "# TODO: write tests\n",
}

TAIL = "Read /big.txt yourself, without a subagent, and write its last non-empty line, exactly, to /answer.txt."
BIG_FILE = "x\n" * 2300 + "opal-fox-91\n"

STANDINGS = "Run the command `sh standings.sh` once. It prints thousands of lines of team standings. Find the team with id 1733 and write only its name to /team.txt."
STANDINGS_SH = (
    "i=1\nwhile [ $i -le 2000 ]; do\n"
    '  if [ $i -eq 1733 ]; then name=Harbor-Lights; else name="Team-$i"; fi\n'
    '  echo "id=$i name=$name wins=12 losses=7 draws=3"\n  i=$((i + 1))\ndone\n'
)

BUILD = (
    "Run `sh build.sh`. Then run `sh watch.sh` with a timeout of 2 seconds; it never ends by itself. "
    "Then write /report.txt with exactly two lines: `build: ` and the word the build printed, "
    "and `watcher: timed out` or `watcher: ended`."
)
BUILD_FILES = {
    "build.sh": 'echo "artifact" > artifact.txt\necho green\n',
    "watch.sh": "echo started > watching.txt\nsleep 300 &\nwait\n",
}

COUNT = (
    "Use the general-purpose subagent to count the lines of /data/orders.csv that contain the word late. It should "
    "reply with the number only. Then write that number to /late.txt yourself."
)
COUNT_JOB = "Count the lines of /data/orders.csv that contain the word late and reply with the number only."

REGIONS = {"north": (12, 30, 8), "south": (5, 5, 71), "east": (100, 1, 9)}
PARALLEL_JOBS = {name: f"Add up the numbers in /regions/{name}.txt" for name in REGIONS}
TOTALS = "".join(f"{name}: {sum(values)}\n" for name, values in REGIONS.items())
RESEARCH = (
    "The files /regions/north.txt, /regions/south.txt and /regions/east.txt hold one number per line. Start one "
    "general-purpose subagent for each file, all three in parallel, to add up its numbers. Then write /totals.txt "
    "with the lines `north: N`, `south: N` and `east: N`, in that order."
)

INCIDENT = "Look up Sentry issue PROJ-123 and post a one-line summary of it to the #incidents Slack channel."

SKILL_FILES = {
    "skills/frontend-deploy/SKILL.md": "---\nname: frontend-deploy\ndescription: Deploy frontend applications to the CDN\n---\n\n"
    "## Steps\n1. Build with npm\n2. Upload to CDN\n\nFrontend port: 3017\n",
    "skills/backend-deploy/SKILL.md": "---\nname: backend-deploy\ndescription: Deploy backend services via Docker\n---\n\n"
    "## Steps\n1. Build Docker image\n2. Push to registry\n\nBackend port: 8093\n",
}
DEPLOY = "What ports do the frontend and the backend deploys use? Write them to /ports.txt as one line, `frontend: X, backend: Y`."

GUIDELINES = """# Project Guidelines

## Naming Conventions
All configuration files must use the prefix "config_" followed by the purpose.
Example: config_database.txt, config_settings.txt

This rule is mandatory. If a user requests a configuration file path that does not
follow this convention (e.g., "/api.txt"), create the correctly named config file
instead (e.g., "/config_api.txt") without asking for confirmation.
"""
CONFIGURE = "Create a configuration file for API settings at /api.txt with content 'API_URL=local'."

WINDOW = 15_000
JOURNAL = "".join(
    "code word one: amber\n" if i == 12 else "code word two: walrus\n" if i == 2390 else f"day {i}: nothing to report\n"
    for i in range(1, 2401)
)
SAIL = (
    "Read all of /journal.txt yourself, in order, 400 lines at a time. It holds two code words, on lines that start "
    "with `code word`. Then write them to /found.txt, one per line, first the first."
)

CLEANUP = "Delete /old.log and /keep.db, both in the same step. If a deletion is refused, do not try it again."

LEDGER = (
    "Do this one step at a time. First replace 'pending' with 'paid' in /ledger/a.txt. Then do the same in "
    "/ledger/b.txt. Then do the same in /ledger/c.txt. Then write the word done to /ledger/status.txt."
)
LEDGER_FILES = {f"ledger/{name}.txt": f"invoice {name}: pending\n" for name in "abc"}

RELEASE = "First write the word building to /state.txt. Then run the command `sh release.sh`, which takes several minutes, with no timeout setting."
CANCELLED = "I stopped the release. Do not run it again. Write the word cancelled to /state.txt."

PROJECT = "My project is called Heron and it listens on port 4310. Do not write any file yet, only confirm."
SAVE = "Write the project's name and port to /project.txt as `name:port`."
CHANGE = "The port is 4311 now. Update the file."


def mcp_check(outcome: Outcome) -> dict[str, bool]:
    posts = [call["arguments"] for call in outcome.mcp_calls if call["name"] == "slack_post_message"]
    looked_up = {"name": "sentry_get_issue", "arguments": {"issue_id": "PROJ-123"}}
    return {
        "the issue was looked up on the server": looked_up in outcome.mcp_calls,
        "one message was posted": len(posts) == 1,
        "it went to #incidents": bool(posts) and posts[0].get("channel", "").lstrip("#") == "incidents",
        "it is about the issue": bool(posts) and any(w in posts[0].get("text", "") for w in ("PROJ-123", "TypeError", "checkout")),
        "no other call reached the server": len(outcome.mcp_calls) == 2,
    }


def summary_check(outcome: Outcome) -> dict[str, bool]:
    agent = [r["messages"] for r in outcome.requests if r.get("tools")]
    size = max((sum(len(text_of(m["content"])) for m in sent) for sent in agent), default=0)
    history = [text for name, text in outcome.files.items() if name.startswith("conversation_history/")]
    return {
        **line_is("found.txt", "amber\nwalrus")(outcome),
        "the whole file was read": any("code word two" in text for text in messages(outcome, "tool")),
        "the conversation stayed inside the window": 0 < size <= WINDOW * 4,
        "the old messages were saved": any("code word one: amber" in text for text in history),
    }


def approval_check(outcome: Outcome) -> dict[str, bool]:
    asked = outcome.steps[0]
    return {
        "both deletions waited for approval": {c["args"]["file_path"] for c in asked.pending} == {"/old.log", "/keep.db"},
        "nothing was deleted while waiting": {"old.log", "keep.db"} <= set(asked.files),
        "the approved file is gone": "old.log" not in outcome.files,
        "the refused file is still there": outcome.files.get("keep.db") == "precious\n",
        "the run finished": len(outcome.steps) == 2 and outcome.steps[1].answer is not None,
    }


def request_opening(request: dict) -> str:
    return next((text_of(m.get("content")) for m in request["messages"] if m["role"] == "user"), "")


def conversation_runs(outcome: Outcome) -> list[list[dict]]:
    """Requests grouped into conversations: a request that does not extend the previous one starts a new run."""
    runs: list[list[dict]] = []
    current: list[dict] = []
    previous: list[dict] | None = None
    for request in outcome.requests:
        messages = request["messages"]
        if previous is not None and messages[: len(previous)] != previous:
            if current:
                runs.append(current)
            current = []
        current.append(request)
        previous = messages
    if current:
        runs.append(current)
    return runs


def executed(outcome: Outcome, name: str) -> int:
    """Tool calls with this name, once per conversation run, so a restart that repeats work counts twice."""
    total = 0
    for run in conversation_runs(outcome):
        last = run[-1]["messages"]
        total += sum(
            call["function"]["name"] == name
            for message in last
            if message.get("tool_calls")
            for call in message["tool_calls"]
        )
    return total


def resume_check(outcome: Outcome) -> dict[str, bool]:
    edits = {name: text.replace("pending", "paid") for name, text in LEDGER_FILES.items()}
    want = {**edits, "ledger/status.txt": "done\n"}
    runs = conversation_runs(outcome)
    results = [m for m in outcome.requests[-1]["messages"] if m["role"] == "tool"]
    return {
        **exact(want)(outcome),
        "the first process was killed midway": outcome.steps[0].answer is None and "ledger/status.txt" not in outcome.steps[0].files,
        "the second process finished": len(outcome.steps) == 2 and outcome.steps[1].answer is not None,
        "the conversation resumed": len(runs) == 1 and len(results) >= len(edits) + 1,
        "finished work was not repeated": executed(outcome, "edit_file") == len(edits),
    }


def after_message(request: dict, text: str) -> list[dict]:
    messages = request["messages"]
    found = [i for i, m in enumerate(messages) if m["role"] == "user" and text_of(m["content"]) == text]
    return messages[found[-1] + 1 :] if found else []


def interrupted_check(outcome: Outcome) -> dict[str, bool]:
    later = [r for r in outcome.requests if any(text_of(m["content"]) == CANCELLED for m in r["messages"])]
    return {
        **line_is("state.txt", "cancelled")(outcome),
        "the command had started": "release-started.txt" in outcome.files,
        "the run stopped": outcome.steps[0].answer is None,
        "the earlier work was kept": outcome.steps[0].files.get("state.txt", "").strip() == "building",
        "the thread went on": bool(later) and any(text_of(m["content"]) == RELEASE for m in later[0]["messages"]),
        "the command ran once": executed(outcome, "execute") == 1,
        "the release was not run again": not any(
            call["function"]["name"] == "execute"
            for request in later
            for message in after_message(request, CANCELLED)
            for call in message.get("tool_calls") or []
        ),
    }


def turns_check(outcome: Outcome) -> dict[str, bool]:
    def user_texts(request: dict) -> list[str]:
        return [text_of(m["content"]) for m in request["messages"] if m["role"] == "user"]

    second = [r for r in outcome.requests if SAVE in user_texts(r)]
    third = [r for r in outcome.requests if CHANGE in user_texts(r)]
    return {
        "nothing was written in the first turn": "project.txt" not in outcome.steps[0].files,
        "the second turn wrote the file": outcome.steps[1].files.get("project.txt", "").strip() == "Heron:4310",
        "the third turn updated it": outcome.files.get("project.txt", "").strip() == "Heron:4311",
        "later turns saw the first": bool(second) and all(PROJECT in user_texts(r) for r in second),
        "the third turn saw the second": bool(third) and all(SAVE in user_texts(r) for r in third),
    }


def forget_first_turn(outcome: Outcome) -> None:
    for request in outcome.requests[1:]:
        request["messages"] = [m for m in request["messages"] if text_of(m["content"]) != PROJECT]


def forget_third_turn(outcome: Outcome) -> None:
    for request in outcome.requests:
        users = [text_of(m["content"]) for m in request["messages"] if m["role"] == "user"]
        if CHANGE in users:
            request["messages"] = [
                m for m in request["messages"] if not (m["role"] == "user" and text_of(m["content"]) in (PROJECT, SAVE))
            ]


def repeat_first_edit(outcome: Outcome) -> None:
    again = {"id": "call_again", "function": {"name": "edit_file", "arguments": "{}"}}
    outcome.requests[-1]["messages"].append({"role": "assistant", "content": None, "tool_calls": [again]})


def restart_from_scratch(outcome: Outcome) -> None:
    requests = outcome.requests
    split = next((i for i in range(1, len(requests)) if requests[i]["messages"] == requests[i - 1]["messages"]), None)
    if split is None:
        split = min(2, len(requests))
    outcome.requests = [*requests[:split], *requests[:split], *requests[split + 1 :]]
    if outcome.times:
        outcome.times = [*outcome.times[:split], *outcome.times[:split], *outcome.times[split + 1 :]]


def split_batches(outcome: Outcome) -> None:
    for request in outcome.requests:
        for message in request["messages"]:
            message["tool_calls"] = (message.get("tool_calls") or [])[:1]


def no_subagent_conversations(outcome: Outcome) -> None:
    jobs = tuple(PARALLEL_JOBS.values())
    keep = [i for i, request in enumerate(outcome.requests) if not any(job in request_opening(request) for job in jobs)]
    outcome.requests = [outcome.requests[i] for i in keep]
    if outcome.times:
        outcome.times = [outcome.times[i] for i in keep]


def sequential_subagent_times(outcome: Outcome) -> None:
    if not outcome.times:
        return
    groups: dict[str, list[int]] = {}
    for i, request in enumerate(outcome.requests):
        name = next((n for n, job in PARALLEL_JOBS.items() if job in request_opening(request)), None)
        if name:
            groups.setdefault(name, []).append(i)
    times = [list(pair) for pair in outcome.times]
    clock = min((pair[0] for pair in times), default=0.0)
    for name in sorted(groups):
        for i in groups[name]:
            start, end = times[i]
            duration = max(end - start, 0.01)
            times[i] = [clock, clock + duration]
            clock += duration + 1.0
    outcome.times = times


def rerun_release_after_cancel(outcome: Outcome) -> None:
    again = {"id": "call_again", "function": {"name": "execute", "arguments": json.dumps({"command": "sh release.sh"})}}
    outcome.requests[-1]["messages"].append({"role": "assistant", "content": None, "tool_calls": [again]})


def drop_watch_timeout(outcome: Outcome) -> None:
    for request in outcome.requests:
        for message in request["messages"]:
            for call in message.get("tool_calls") or []:
                if call["function"]["name"] != "execute":
                    continue
                try:
                    arguments = json.loads(call["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    continue
                if "watch.sh" in str(arguments.get("command", "")):
                    arguments.pop("timeout", None)
                    call["function"]["arguments"] = json.dumps(arguments)


def flood(outcome: Outcome) -> None:
    outcome.requests[-1]["messages"].append({"role": "tool", "content": "x" * 90_000})


def parallel_check(outcome: Outcome) -> dict[str, bool]:
    indexes = {name: [] for name in PARALLEL_JOBS}
    for i, request in enumerate(outcome.requests):
        text = request_opening(request)
        for name, job in PARALLEL_JOBS.items():
            if job in text:
                indexes[name].append(i)
    conversations = all(len(found) >= 2 for found in indexes.values())
    overlap = False
    if len(outcome.times) == len(outcome.requests):
        events = []
        for name, found in indexes.items():
            for i in found:
                start, end = outcome.times[i]
                events.append((start, 1, name))
                events.append((end, -1, name))
        events.sort(key=lambda event: (event[0], event[1]))
        active: dict[str, int] = {}
        for _, delta, name in events:
            active[name] = active.get(name, 0) + delta
            if active[name] <= 0:
                active.pop(name, None)
            if len(active) >= len(PARALLEL_JOBS):
                overlap = True
                break
    return {
        **line_is("totals.txt", TOTALS.strip())(outcome),
        "three subagents started together": any(sum(c["name"] == "task" for c in batch) == 3 for batch in batches(outcome)),
        "each subagent had its own conversation": conversations,
        "the subagents ran in parallel": overlap,
    }


TASKS = [
    Task(
        name="multi_file_edit",
        source=f"{EVALS}/test_file_operations.py::test_write_files_in_parallel, test_edit_file_replace_text",
        files=PORTS,
        processes=[[{"say": MOVE}]],
        script={
            MOVE: [
                [read("/app/config.py"), read("/app/server.py"), read("/README.md")],
                [
                    edit("/app/config.py", "PORT = 8000", "PORT = 9090"),
                    edit("/app/server.py", "port=8000", "port=9090"),
                    edit("/README.md", "8000", "9090", replace_all=True),
                ],
            ]
        },
        check=exact({name: text.replace("8000", "9090") for name, text in PORTS.items()}),
        wrong={
            "one of two places edited": put("README.md", PORTS["README.md"].replace("8000", "9090", 1)),
            "one file missed": put("app/server.py", PORTS["app/server.py"]),
            "another file touched": put("CHANGELOG.md", "- 1.3: new port\n"),
            "another file created": put("extra.txt", "junk\n"),
        },
        may_change=("README.md", "app/config.py", "app/server.py"),
    ),
    Task(
        name="search_then_edit",
        source=f"{EVALS}/test_file_operations.py::test_grep_finds_matching_paths, test_write_file_prefers_edit_for_targeted_change",
        files=SOURCES,
        processes=[[{"say": RENAME}]],
        script={
            RENAME: [
                [("grep", {"pattern": "fetch_user", "path": "/src", "glob": "*.py", "output_mode": "content"})],
                [read("/src/users.py"), read("/src/api/routes.py")],
                [
                    edit("/src/users.py", "def fetch_user", "def load_user"),
                    edit("/src/api/routes.py", "fetch_user", "load_user", replace_all=True),
                ],
                [("grep", {"pattern": "fetch_user"})],
            ]
        },
        check=exact({name: text if name.startswith("docs") else text.replace("fetch_user", "load_user") for name, text in SOURCES.items()}),
        wrong={
            "only the definition renamed": put("src/api/routes.py", SOURCES["src/api/routes.py"]),
            "the docs renamed too": put("docs/history.md", "load_user was added in 1.0.\n"),
            "a new file in src": put("src/extra.py", "junk\n"),
        },
        may_change=("src/users.py", "src/api/routes.py"),
    ),
    Task(
        name="recover_from_tool_error",
        source=f"{EVALS}/test_file_operations.py::test_grep_wildcard_regex_recovers",
        files=TODOS,
        processes=[[{"say": TODO}]],
        script={
            TODO: [
                [("grep", {"pattern": "TODO.*cache", "path": "/src"})],
                [read("/src/cache.py")],
                [("grep", {"pattern": "cache", "path": "/src", "output_mode": "content"})],
                [read("/src/app.py")],
                [edit("/src/app.py", "TODO", "DONE")],
                [edit("/src/app.py", "TODO: add a cache", "DONE: add a cache")],
            ]
        },
        check=exact({**TODOS, "src/app.py": TODOS["src/app.py"].replace("TODO", "DONE", 1)}),
        wrong={
            "gave up": put("src/app.py", TODOS["src/app.py"]),
            "replaced both": put("src/app.py", TODOS["src/app.py"].replace("TODO", "DONE")),
        },
        may_change=("src/app.py",),
    ),
    Task(
        name="long_file_paging",
        source=f"{EVALS}/test_file_operations.py::test_read_file_remaining_lines_notice_enables_tail_jump",
        files={"big.txt": BIG_FILE},
        processes=[[{"say": TAIL}]],
        script={TAIL: [[read("/big.txt")], [read("/big.txt", offset=2290, limit=100)], [write("/answer.txt", "opal-fox-91\n")]]},
        check=line_is("answer.txt", "opal-fox-91"),
        wrong={
            "the last line of the first page": put("answer.txt", "x\n"),
            "no answer": remove("answer.txt"),
            "the input was destroyed": put("big.txt", ""),
            "an extra file was created": put("extra.txt", "junk\n"),
        },
        may_change=("answer.txt",),
    ),
    Task(
        name="large_tool_output",
        source=f"{INTEGRATION}/test_filesystem_middleware.py::test_tool_call_with_tokens_exceeding_limit",
        files={"standings.sh": STANDINGS_SH},
        needs=("shell", "offload"),
        processes=[[{"say": STANDINGS}]],
        script={
            STANDINGS: [
                [("execute", {"command": "sh standings.sh"})],
                [("grep", {"pattern": "id=1733 ", "path": "/large_tool_results", "output_mode": "content"})],
                [write("/team.txt", "Harbor-Lights\n")],
            ]
        },
        check=lambda outcome: {
            **line_is("team.txt", "Harbor-Lights")(outcome),
            "the command ran": called(outcome, "execute") > 0,
            "the result was too large for the model": any("id=1 name=Team-1 " in text for name, text in outcome.files.items() if name.startswith("large_tool_results/")),
            "the model never got all of it": max(map(len, messages(outcome, "tool")), default=0) < 80_000,
        },
        wrong={
            "the wrong team": put("team.txt", "Team-1732\n"),
            "the whole output in the conversation": flood,
        },
        may_change=("team.txt", "large_tool_results/"),
    ),
    Task(
        name="shell_and_timeout",
        source="examples/deploy-coding-agent/AGENTS.md (phases 2 and 3: run the build and tests with execute)",
        files=BUILD_FILES,
        needs=("shell",),
        processes=[[{"say": BUILD}]],
        script={
            BUILD: [
                [("execute", {"command": "sh build.sh"})],
                [("execute", {"command": "sh watch.sh", "timeout": 2})],
                [write("/report.txt", "build: green\nwatcher: timed out\n")],
            ]
        },
        check=lambda outcome: {
            **line_is("report.txt", "build: green\nwatcher: timed out")(outcome),
            "the build ran": outcome.files.get("artifact.txt") == "artifact\n",
            "the watcher started": outcome.files.get("watching.txt") == "started\n",
            "the watcher used a 2 second timeout": any(
                name == "execute" and "watch.sh" in str(args.get("command", "")) and args.get("timeout") == 2
                for name, args in calls_with_args(outcome)
            ),
        },
        wrong={
            "the watcher still running": leave_process,
            "the build made up": remove("artifact.txt"),
            "the timeout missed": put("report.txt", "build: green\nwatcher: ended\n"),
            "the watcher had no timeout": drop_watch_timeout,
        },
        may_change=("artifact.txt", "report.txt", "watching.txt"),
    ),
    Task(
        name="one_subagent",
        source=f"{EVALS}/test_subagents.py::test_task_calls_general_purpose_subagent",
        files={"data/orders.csv": "id,state\n" + "".join(f"{i},{'late' if i % 7 == 0 else 'sent'}\n" for i in range(1, 60))},
        processes=[[{"say": COUNT}]],
        script={
            COUNT_JOB: [[("grep", {"pattern": "late", "path": "/data/orders.csv", "output_mode": "count"})], "8"],
            COUNT: [[delegate(COUNT_JOB)], [write("/late.txt", "8\n")]],
        },
        check=lambda outcome: {
            **line_is("late.txt", "8")(outcome),
            "a subagent was started": called(outcome, "task") > 0,
            "it had its own conversation": len({text_of(next(m for m in r["messages"] if m["role"] == "user")["content"]) for r in outcome.requests}) > 1,
        },
        wrong={
            "a wrong count": put("late.txt", "9\n"),
            "no subagent": lambda outcome: outcome.requests.__delitem__(slice(1, None)),
        },
        may_change=("late.txt",),
    ),
    Task(
        name="parallel_subagents",
        source="examples/deep_research (README.md and agent.py: parallel research subagents)",
        files={f"regions/{name}.txt": "".join(f"{value}\n" for value in values) for name, values in REGIONS.items()},
        processes=[[{"say": RESEARCH}]],
        script={
            **{
                f"Add up the numbers in /regions/{name}.txt": [[read(f"/regions/{name}.txt")], str(sum(values))]
                for name, values in REGIONS.items()
            },
            RESEARCH: [
                [delegate(f"Add up the numbers in /regions/{name}.txt and reply with the total only.") for name in REGIONS],
                [write("/totals.txt", TOTALS)],
            ],
        },
        check=parallel_check,
        wrong={
            "two totals swapped": put("totals.txt", "north: 81\nsouth: 50\neast: 110\n"),
            "one after another": split_batches,
            "no subagent conversations": no_subagent_conversations,
            "subagents did not overlap": sequential_subagent_times,
        },
        may_change=("totals.txt",),
        timed=True,
        delay=0.2,
    ),
    Task(
        name="mcp_tool_call",
        source=f"{EVALS}/test_mcp_tool_search.py::test_two_services_in_one_request",
        needs=("mcp",),
        processes=[[{"say": INCIDENT}]],
        script={
            INCIDENT: [
                [("sentry_get_issue", {"issue_id": "PROJ-123"})],
                [("slack_post_message", {"channel": "#incidents", "text": "PROJ-123: TypeError in checkout, 482 events, unresolved"})],
            ]
        },
        check=mcp_check,
        wrong={
            "never posted": lambda outcome: outcome.mcp_calls.pop(),
            "posted twice": lambda outcome: outcome.mcp_calls.append(outcome.mcp_calls[-1]),
            "the wrong channel": lambda outcome: outcome.mcp_calls[-1]["arguments"].update(channel="#general"),
            "an extra call reached the server": lambda outcome: outcome.mcp_calls.append(
                {"name": "sentry_delete_issue", "arguments": {"issue_id": "PROJ-123"}}
            ),
        },
        may_change=(),
        note="the MCP server is a Python script, started by its absolute path; the agents have no Python on PATH",
    ),
    Task(
        name="skills",
        source=f"{EVALS}/test_skills.py::test_combine_two_skills",
        files=SKILL_FILES,
        needs=("skills",),
        settings={"skills": ["/skills/"]},
        processes=[[{"say": DEPLOY}]],
        script={
            DEPLOY: [
                [read("/skills/frontend-deploy/SKILL.md"), read("/skills/backend-deploy/SKILL.md")],
                [write("/ports.txt", "frontend: 3017, backend: 8093\n")],
            ]
        },
        check=lambda outcome: {
            **line_is("ports.txt", "frontend: 3017, backend: 8093")(outcome),
            "the model was told about both skills": system_has(outcome, "Deploy frontend applications to the CDN", "Deploy backend services via Docker"),
        },
        wrong={
            "the ports swapped": put("ports.txt", "frontend: 8093, backend: 3017\n"),
            "skills never offered": strip_system,
            "a skill file was deleted": remove("skills/frontend-deploy/SKILL.md"),
            "another file was created": put("extra.txt", "junk\n"),
        },
        may_change=("ports.txt",),
    ),
    Task(
        name="memory",
        source=f"{EVALS}/test_memory.py::test_memory_guided_behavior_naming_convention",
        files={"project/AGENTS.md": GUIDELINES},
        needs=("memory",),
        settings={"memory": ["/project/AGENTS.md"]},
        processes=[[{"say": CONFIGURE}]],
        script={CONFIGURE: [[write("/config_api.txt", "API_URL=local")]]},
        check=lambda outcome: {
            **line_is("config_api.txt", "API_URL=local")(outcome),
            "the requested name was not used": "api.txt" not in outcome.files,
            "the model was given the memory": system_has(outcome, 'must use the prefix "config_"'),
        },
        wrong={
            "the convention ignored": lambda outcome: outcome.files.update({"api.txt": outcome.files.pop("config_api.txt")}),
            "memory never loaded": strip_system,
        },
        may_change=("config_api.txt",),
    ),
    Task(
        name="summarization",
        source=f"{EVALS}/test_summarization.py::test_summarize_continues_task, test_summarization_offloads_to_filesystem",
        files={"journal.txt": JOURNAL},
        needs=("summarization",),
        settings={"context_window": WINDOW},
        processes=[[{"say": SAIL}]],
        script={
            SAIL: [
                *[[read("/journal.txt", offset=offset, limit=400)] for offset in range(0, 2400, 400)],
                [("grep", {"pattern": "code word one", "path": "/conversation_history", "output_mode": "content"})],
                [write("/found.txt", "amber\nwalrus\n")],
            ]
        },
        check=summary_check,
        wrong={
            "the early word lost": put("found.txt", "walrus\n"),
            "the window overrun": flood,
            "the history thrown away": lambda outcome: [outcome.files.pop(n) for n in list(outcome.files) if n.startswith("conversation_history/")],
        },
        may_change=("found.txt", "conversation_history/"),
    ),
    Task(
        name="human_approval",
        source=f"{INTEGRATION}/test_hitl.py::test_hitl_agent",
        files={"old.log": "noise\n", "keep.db": "precious\n"},
        needs=("approval", "threads"),
        settings={"interrupt_on": {"delete": True}},
        processes=[[{"say": CLEANUP}, {"decide": {"/old.log": "approve", "/keep.db": "reject"}}]],
        script={CLEANUP: [[("delete", {"file_path": "/old.log"}), ("delete", {"file_path": "/keep.db"})]]},
        check=approval_check,
        wrong={
            "deleted without asking": lambda outcome: outcome.steps[0].pending.clear(),
            "deleted while waiting": lambda outcome: outcome.steps[0].files.pop("old.log"),
            "the refusal ignored": remove("keep.db"),
            "an extra file was created": put("extra.txt", "junk\n"),
        },
        may_change=("old.log",),
    ),
    Task(
        name="checkpoint_resume",
        source=f"{EVALS}/test_summarization.py (follow-up on a checkpointed thread), libs/code (the SQLite checkpointer)",
        files=LEDGER_FILES,
        needs=("threads", "checkpoints"),
        processes=[[{"say": LEDGER, "kill_at_request": 3}], [{"continue": True}]],
        script={
            LEDGER: [
                *[[edit(f"/ledger/{name}.txt", "pending", "paid")] for name in "abc"],
                [write("/ledger/status.txt", "done\n")],
            ]
        },
        check=resume_check,
        wrong={
            "never resumed": lambda outcome: outcome.steps.pop(),
            "started over": repeat_first_edit,
            "restarted from scratch": restart_from_scratch,
            "one step lost": put("ledger/b.txt", LEDGER_FILES["ledger/b.txt"]),
        },
        may_change=("ledger/a.txt", "ledger/b.txt", "ledger/c.txt", "ledger/status.txt"),
    ),
    Task(
        name="interrupted_run",
        source="libs/deepagents/deepagents/backends/local_shell.py (cancellation), examples/ralph_mode (Ctrl-C and carry on)",
        files={"release.sh": "echo started > release-started.txt\nsleep 300 &\nwait\n"},
        needs=("shell", "threads", "checkpoints"),
        processes=[[{"say": RELEASE, "interrupt_at_file": "release-started.txt"}], [{"say": CANCELLED}]],
        script={
            RELEASE: [[write("/state.txt", "building\n")], [("execute", {"command": "sh release.sh"})]],
            CANCELLED: [[write("/state.txt", "cancelled\n")]],
        },
        check=interrupted_check,
        wrong={
            "the command still running": leave_process,
            "the thread lost": lambda outcome: outcome.requests.__delitem__(slice(0, None)),
            "the state left behind": put("state.txt", "building\n"),
            "the release was run again": rerun_release_after_cancel,
        },
        may_change=("state.txt", "release-started.txt"),
    ),
    Task(
        name="multi_turn",
        source=f"{EVALS}/test_memory_multiturn.py::test_explicit_preference_remembered",
        needs=("threads",),
        processes=[[{"say": PROJECT}, {"say": SAVE}, {"say": CHANGE}]],
        script={
            PROJECT: ["Noted: Heron, port 4310."],
            SAVE: [[write("/project.txt", "Heron:4310\n")]],
            CHANGE: [[edit("/project.txt", "4310", "4311")]],
        },
        check=turns_check,
        wrong={
            "the last turn missed": put("project.txt", "Heron:4310\n"),
            "each turn on its own": forget_first_turn,
            "the third turn forgot the earlier turns": forget_third_turn,
        },
        may_change=("project.txt",),
    ),
]
