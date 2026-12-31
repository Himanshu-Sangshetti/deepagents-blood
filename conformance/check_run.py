"""`deepagents run` against upstream Python on conversations the end-to-end tasks do not have: both must send the same
requests, leave the same files and end the same way."""

import http.server
import json
import os
import re
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "conformance"), str(REPO / "conformance/scripted"), str(REPO / ".upstream/repo/libs/deepagents")]

import check_async_subagents as agent_server  # noqa: E402
import report  # noqa: E402
import sides  # noqa: E402
from deepagents import create_deep_agent  # noqa: E402
from deepagents.backends import FilesystemBackend, LocalShellBackend  # noqa: E402
from check_chat_models import CONTENTS, asked, response, response_stream, said  # noqa: E402
from deepagents.middleware import filesystem  # noqa: E402
from fake_model import server  # noqa: E402
from deepagents.middleware.rubric import RubricMiddleware  # noqa: E402
from langchain.agents import factory  # noqa: E402
from langchain.agents.middleware import TodoListMiddleware  # noqa: E402
from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_anthropic.data import _profiles as anthropic_profiles  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402
from langchain_openai.data import _profiles  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

# Reading videos is not ported, so upstream runs as without its optional packages.
filesystem.video_dependencies_available = lambda: False

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")
TODO = {"content": "it's \"one\" é\n", "status": "pending"}


def call(name: str, arguments: object, call_id: str | None = "c") -> dict:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": text}}


def calls(*items: dict) -> dict:
    return {"content": None, "tool_calls": [{**item, "id": f"{item['id']}{i}"} for i, item in enumerate(items)]}


def run(command: str, **options: object) -> dict:
    return calls(call("execute", {"command": command, **options}))


def outside(name: str, **arguments: object) -> list:
    return [calls(call(name, arguments))]


# name: (environment, replies); a reply is a message, or a status and a body. The last one repeats.
CASES: dict[str, tuple[dict, list]] = {
    "text blocks and escapes": ({}, [calls(call("write_file", {"file_path": "/é 😀.txt", "content": "\u007f\u0001\t/\\\"é"})), calls(call("ls", {"path": "/"}))]),
    "arguments that are not JSON": ({}, [calls(call("ls", '{"path": '), call("ls", {"path": "/"}))]),
    "arguments cut off": ({}, [calls(call("write_file", '{"file_path": "/cut.txt", "content": "line\\nhal')), calls(call("ls", "[]"), call("ls", "7"), call("ls", "null"))]),
    "no arguments": ({}, [calls(call("ls", ""), call("ls", "{}"), call("glob", {"pattern": 5}))]),
    "a tool that does not exist": ({}, [calls(call("fly", {"to": "x"}))]),
    "text next to calls": ({}, [{"content": "I will look.", "tool_calls": [call("ls", {"path": "/"})]}]),
    "numbers as the model wrote them": ({}, [calls(call("read_file", '{"file_path":"/a.txt","offset":1.0,"limit":2}'))]),
    "an image and a document": ({}, [calls(call("read_file", {"file_path": "/dot.png"}), call("read_file", {"file_path": "/doc.pdf"}))]),
    "a refused image": ({}, [calls(call("read_file", {"file_path": "/dot.png"})), (400, {"error": {"message": "no images"}}), {"content": "ok"}]),
    "todos": ({"TODOS": "1"}, [calls(call("write_todos", {"todos": [{**TODO, "extra": 1}]})), calls(call("write_todos", {"todos": []}))]),
    "two todo lists at once": ({"TODOS": "1"}, [calls(call("write_todos", {"todos": [TODO]}), call("write_todos", {"todos": []}), call("ls", {"path": "/"}))]),
    "wrong todos": ({"TODOS": "1"}, [
        calls(call("write_todos", {})), calls(call("write_todos", {"todos": "x"})),
        calls(call("write_todos", {"todos": [3, {"content": 1, "status": "no"}, {"content": "a"}]})),
    ]),
    "a subagent without todos": ({"TODOS": "1"}, [calls(call("task", {"description": "look", "subagent_type": "general-purpose"})), {"content": "seen  \n"}]),
    "a subagent that does not exist": ({}, [calls(call("task", {"description": "look", "subagent_type": "nobody"}))]),
    "a refusal": ({}, [{"content": None, "refusal": "I cannot do that."}]),
    "a server error": ({}, [(500, {"error": {"message": "broken"}})]),
    "a key that is refused": ({}, [(401, {"error": {"message": "who?"}})]),
    "a dotted path": ({}, outside("read_file", file_path="/../secret.txt")),
    "listing past the root": ({}, outside("ls", path="/../")),
    "a link to a file outside": ({}, outside("read_file", file_path="/out/secret.txt")),
    "writing through a link": ({}, outside("write_file", file_path="/dangling", content="x")),
    "writing under a link": ({}, outside("write_file", file_path="/out/made.txt", content="x")),
    "editing through a link": ({}, outside("edit_file", file_path="/out/secret.txt", old_string="marker", new_string="x")),
    "deleting through a link": ({}, outside("delete", file_path="/out/secret.txt")),
    "listing a link": ({}, outside("ls", path="/out")),
    "searching past a link": ({}, [calls(call("grep", {"pattern": "marker"}), call("glob", {"pattern": "**/*"}), call("ls", {"path": "/"}), call("grep", {"pattern": "marker", "path": "/out"}), call("glob", {"pattern": "*", "path": "/out"}))]),
}

TOO_LONG = "/" + "n" * 300
CASES |= {
    "sound and film": ({}, [calls(*(call("write_file", {"file_path": f"/x.{end}", "content": "é"}) for end in ("mp3", "wav", "mp4"))), calls(*(call("read_file", {"file_path": f"/x.{end}"}) for end in ("mp3", "wav", "mp4")))]),
    "a name that is too long": ({}, [calls(
        call("ls", {"path": TOO_LONG}), call("read_file", {"file_path": TOO_LONG}), call("write_file", {"file_path": TOO_LONG, "content": "x"}), call("edit_file", {"file_path": TOO_LONG, "old_string": "a", "new_string": "b"}),
        call("delete", {"file_path": TOO_LONG}), call("glob", {"pattern": "*", "path": TOO_LONG}), call("grep", {"pattern": "x", "path": TOO_LONG}), call("ls", {"path": f"{TOO_LONG}/a"}),
    )]),
    "a task of the wrong types": ({}, [calls(call("task", {"description": 1.0, "subagent_type": "general-purpose"}), call("task", {"description": "look", "subagent_type": None}), call("task", {"subagent_type": []}))]),
    "a garbled call without a name": ({}, [calls(call("", "nonsense"), call("ls", {"path": "/"}))]),
    "a newline to search for": ({}, [calls(call("write_file", {"file_path": "/end.txt", "content": "a\nb\n\nc"})), calls(call("grep", {"pattern": "\n", "output_mode": "count"}), call("grep", {"pattern": "c\n", "output_mode": "content"}))]),
    "a backslash before a letter": ({}, [calls(call("grep", {"pattern": "\\é"}), call("grep", {"pattern": "\\d"}))]),
}

TURNS = ("go", "and é\n\"then\"", "stop")
CASES |= {
    "three turns": ({"THREAD": "1"}, [{"content": "one"}, calls(call("ls", {"path": "/"})), {"content": "two"}, {"content": ""}]),
    "todos over turns": ({"THREAD": "1", "TODOS": "1"}, [calls(call("write_todos", {"todos": [TODO]})), {"content": "a"}, calls(call("write_todos", {"todos": []}))]),
    "a garbled call before the next turn": ({"THREAD": "1"}, [{"content": "x", "tool_calls": [call("ls", '{"path": ')]}, {"content": "one"}]),
    "an image over turns": ({"THREAD": "1"}, [calls(call("read_file", {"file_path": "/dot.png"})), {"content": "one"}]),
    "a turn that fails": ({"THREAD": "1"}, [{"content": "one"}, (500, {"error": {"message": "broken"}})]),
    "commands": ({"EXECUTE": "1"}, [run("cat a.txt; echo oops >&2; exit 3"), run("pwd; echo hi > made-here.txt"), run("true"), run("")]),
    "command limits": ({"EXECUTE": "1"}, [run("echo early; sleep 30", timeout=1), run("ls", timeout=-1), run("ls", timeout=4000), run("ls", timeout=0)]),
    "long output": ({"EXECUTE": "1"}, [run("i=0; while [ $i -lt 9000 ]; do echo line-$i-xxxx; i=$((i+1)); done")]),
    "commands of one turn": ({"EXECUTE": "1"}, [calls(call("execute", {"command": "echo a"}), call("execute", {"command": "echo b"}))]),
    "commands of a subagent": ({"EXECUTE": "1"}, [calls(call("task", {"description": "look", "subagent_type": "general-purpose"})), run("echo sub"), {"content": "seen"}]),
    "deleting a tree too deep to name": ({"EXECUTE": "1"}, [run("mkdir top && cd top && i=0 && while [ $i -lt 100 ]; do mkdir " + "d" * 50 + " && cd " + "d" * 50 + "; i=$((i+1)); done"), calls(call("delete", {"file_path": "/top"})), calls(call("ls", {"path": "/top"}))]),
    "deleting what cannot be listed": ({"EXECUTE": "1"}, [
        run("mkdir -p top/in && chmod 0 top/in"), calls(call("delete", {"file_path": "/top"})), calls(call("delete", {"file_path": "/top/in"})),
        run("chmod 700 top/in && touch top/in/f && chmod 500 top/in"), calls(call("delete", {"file_path": "/top"})), run("chmod 700 top/in"),
    ]),
    "no commands without the setting": ({}, [run("echo no")]),
}


class Odd:
    """A reply no OpenAI server should give: `message` as it is, or streamed as `deltas`."""

    def __init__(self, message: object, *deltas: dict, choices: object = None) -> None:
        self.message, self.deltas, self.choices = message, list(deltas), choices


def odd_calls(tool_calls: object) -> Odd:
    message = {"role": "assistant", "content": None, "tool_calls": tool_calls}
    items = [{"index": i, **item} if isinstance(item, dict) else item for i, item in enumerate(tool_calls)] if isinstance(tool_calls, list) else tool_calls
    return Odd(message, {**message, "tool_calls": items})


def with_usage(usage: object) -> tuple[int, dict]:
    choice = {"index": 0, "message": {"role": "assistant", "content": "one"}, "finish_reason": "stop"}
    return 200, {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice], "usage": usage}


def text_blocks(*texts: str) -> list:
    return [{"type": "text", "text": text} for text in texts]



def no_id(name: str, arguments: object) -> dict:
    return {"content": None, "tool_calls": [call(name, arguments, None)]}


DELEGATE = calls(call("task", {"description": "look", "subagent_type": "general-purpose"}))
CASES |= {
    "a refusal in a subagent": ({}, [DELEGATE, {"content": None, "refusal": "no"}]),
    "a refusal in a subagent of a thread": ({"THREAD": "1"}, [DELEGATE, {"content": None, "refusal": "no"}]),
    "an error in a subagent": ({}, [DELEGATE, (400, {"error": {"message": "bad"}})]),
    "a bad message in a subagent": ({}, [DELEGATE, Odd({"role": "assistant", "content": 5}, {"content": 5})]),
    "bad arguments in a subagent": ({}, [DELEGATE, odd_calls([{"id": "c", "type": "function", "function": {"name": "ls", "arguments": 7}}])]),
    "a bad call in a subagent": ({}, [DELEGATE, odd_calls([None])]),
    "a call without an id": ({}, [no_id("write_file", {"file_path": "/n.txt", "content": "x"})]),
    "a call without an id over turns": ({"THREAD": "1"}, [{"content": "one"}, no_id("ls", {"path": "/"})]),
    "a call with an empty id": ({}, [{"content": None, "tool_calls": [call("ls", {"path": "/"}, "")]}]),
    "one of two calls without an id": ({}, [{"content": None, "tool_calls": [call("write_file", {"file_path": "/m.txt", "content": "x"}), call("ls", {"path": "/"}, None)]}]),
    "bad arguments without an id": ({}, [no_id("ls", {"path": 5})]),
    "broken arguments without an id": ({"THREAD": "1"}, [no_id("ls", "{")]),
    "a missing tool without an id": ({}, [no_id("fly", {})]),
    "a task without an id": ({}, [no_id("task", {"description": "look", "subagent_type": "general-purpose"})]),
    "a task for nobody without an id": ({}, [no_id("task", {"description": "look", "subagent_type": "nobody"})]),
    "a call without an id in a subagent": ({}, [DELEGATE, no_id("ls", {"path": "/"})]),
    "todos without an id": ({"TODOS": "1"}, [no_id("write_todos", {"todos": [TODO]})]),
    "two todo lists without ids": ({"TODOS": "1"}, [{"content": None, "tool_calls": [call("write_todos", {"todos": []}, None)] * 2}]),
    "a command without an id": ({"EXECUTE": "1"}, [no_id("execute", {"command": "echo hi > ran.txt"})]),
    "choices that are a number": ({}, [Odd(None, choices=5)]),
    "choices that are an object": ({}, [Odd(None, choices={"a": 1})]),
    "text in blocks": ({}, [{"content": text_blocks("hello", " world")}]),
    "text in blocks over turns": ({"THREAD": "1"}, [{"content": text_blocks("hello", " world")}]),
    "text in blocks over chunks": ({}, [Odd({"role": "assistant", "content": text_blocks("hello", " world")}, {"role": "assistant", "content": text_blocks("hello")}, {"content": text_blocks(" world")})]),
    "text, then blocks": ({}, [Odd({"role": "assistant", "content": text_blocks("a", "b")}, {"role": "assistant", "content": "a"}, {"content": text_blocks("b")})]),
    "a name": ({"THREAD": "1"}, [{"content": "one", "name": "bob"}]),
    "audio": ({"THREAD": "1"}, [{"content": "one", "audio": {"id": "au", "data": "", "expires_at": 1, "transcript": "t"}}]),
    "a function call of the old kind": ({"THREAD": "1"}, [{"content": None, "function_call": {"name": "f", "arguments": "{}"}}]),
    "a function call with text": ({"THREAD": "1"}, [{"content": "one", "function_call": {"name": "f", "arguments": "{}"}}]),
    "a message that is text": ({}, [Odd("hi", {"role": "assistant", "content": "hi"})]),
    "content that is a number": ({}, [Odd({"role": "assistant", "content": 5}, {"role": "assistant", "content": 5})]),
    "content that is false": ({}, [Odd({"role": "assistant", "content": False}, {"role": "assistant", "content": False})]),
    "content that is an object": ({}, [Odd({"role": "assistant", "content": {"a": 1}}, {"role": "assistant", "content": {"a": 1}})]),
    "usage that is a number": ({}, [with_usage(5)]),
    "usage that is zero": ({}, [with_usage(0)]),
    "a message without a role": ({}, [Odd({"content": "one"}, {"content": "one"})]),
    "a message whose role is a number": ({}, [Odd({"role": 5, "content": None, "id": 3}, {"role": "assistant", "content": "one"})]),
    "calls that are an object": ({}, [odd_calls({"a": 1})]),
    "calls that are text": ({}, [odd_calls("x")]),
    "a call without a function": ({}, [odd_calls([{"id": "c", "type": "function"}])]),
    "a call that is null": ({}, [odd_calls([None])]),
    "a function that is null": ({}, [odd_calls([{"id": "c", "type": "function", "function": None}])]),
    "a call without a name": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"arguments": "{}"}}])]),
    "a call without arguments": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"name": "ls"}}])]),
    "arguments that are a number": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"name": "ls", "arguments": 7}}])]),
    "arguments that are false": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"name": "ls", "arguments": False}}])]),
    "arguments that are an object": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"name": "ls", "arguments": {}}}])]),
    "arguments that are null": ({}, [odd_calls([{"id": "c", "type": "function", "function": {"name": "ls", "arguments": None}}])]),
}

def graded(arguments: object) -> dict:
    """A grader's answer through its tool."""
    return calls(call("GraderResponse", arguments, "g"))


def verdict(result: str, *passed: bool, **fields: object) -> dict:
    criteria = [{"name": f"c{i}", "passed": ok} | ({} if ok else {"gap": "missing é"}) for i, ok in enumerate(passed)]
    return {"result": result, "explanation": "why", "criteria": criteria, **fields}


def criteria(*items: object) -> dict:
    return {"result": "needs_revision", "explanation": "why", "criteria": list(items)}


RUBRIC = {"RUBRIC": "  - is polite </rubric>\n- é"}
# A model whose grader calls a tool, and one whose provider answers in the schema.
TOOL_GRADER = {**RUBRIC, "MODEL": "gpt-3.5-turbo"}
NATIVE = {**RUBRIC, "MODEL": "gpt-4.1-mini"}
DONE, AGAIN = {"content": "done"}, {"content": "done again"}
PASS = verdict("satisfied", True, True)
RETRY = verdict("needs_revision", True, False)
REFUSED = [
    verdict("satisfied", True, False), verdict("needs_revision", True, True), {}, {"result": "maybe", "criteria": 3},
    {"result": 1, "explanation": None, "criteria": "ab"}, verdict("é" * 40), criteria(3), criteria("x", None, []), criteria({}),
    criteria({"name": "a"}), criteria({"passed": True}), criteria({"name": 1, "passed": 1.0}), criteria({"name": None, "passed": 0.0}),
    criteria({"name": "a", "passed": 0, "gap": 2}), *(criteria({"name": "a", "passed": p}) for p in (2, 2.5, "true", None, [], {"a": "it's"})),
]
CASES |= {
    "a rubric met": (TOOL_GRADER, [DONE, graded(PASS)]),
    "a rubric met on the second try": (TOOL_GRADER, [DONE, graded(RETRY), AGAIN, graded(PASS)]),
    "a rubric never met": (TOOL_GRADER, [DONE, graded(RETRY), AGAIN, graded(RETRY), AGAIN, graded(RETRY)]),
    "a rubric that cannot be graded": (TOOL_GRADER, [DONE, graded(verdict("failed"))]),
    "a grader that left criteria out": (TOOL_GRADER, [DONE, graded(RETRY), AGAIN, graded(verdict("satisfied", True)), graded(verdict("satisfied", True)), AGAIN, graded(PASS)]),
    "a grader that answers with text first": (TOOL_GRADER, [DONE, {"content": "fine"}, graded(PASS)]),
    "a grader that calls another tool": (TOOL_GRADER, [DONE, calls(call("ls", {"path": "/"})), graded(PASS)]),
    "a grader that answers twice at once": (TOOL_GRADER, [DONE, calls(call("GraderResponse", PASS, "a"), call("GraderResponse", PASS, "b")), graded(PASS)]),
    "a grader that fails": (TOOL_GRADER, [DONE, (400, {"error": {"message": "bad"}})]),
    **{f"a grader's answer refused {i}": (TOOL_GRADER, [DONE, graded(bad), graded(PASS)]) for i, bad in enumerate(REFUSED)},
    "a native grader": (NATIVE, [DONE, {"content": json.dumps(RETRY)}, AGAIN, {"content": json.dumps(PASS)}]),
    **{f"a native grader that is refused {i}": (NATIVE, [DONE, {"content": bad}]) for i, bad in enumerate(("[1]", "5", "nope", json.dumps(verdict("satisfied", False)), "{}"))},
    "a rubric over turns": ({**TOOL_GRADER, "THREAD": "1"}, [DONE, graded(RETRY), AGAIN, graded(PASS), AGAIN, graded(PASS), DONE, graded(PASS)]),
    "a rubric with tools and a subagent": ({**NATIVE, "TODOS": "1"}, [calls(call("write_todos", {"todos": [TODO]})), DELEGATE, {"content": "seen"}, DONE, {"content": json.dumps(PASS)}]),
    "a rubric graded over Responses": ({**RUBRIC, "MODEL": "gpt-5.1-codex"}, [DONE, {"content": json.dumps(RETRY)}, AGAIN, {"content": json.dumps(PASS)}]),
    "a rubric graded as a stream": ({**TOOL_GRADER, "STREAM": "1"}, [DONE, graded(RETRY), AGAIN, graded(PASS)]),
    "a rubric graded by a profiled model": ({**RUBRIC, "MODEL": "gpt-5.6"}, [DONE, {"content": json.dumps(PASS)}]),
    "a rubric graded by a Claude model": ({**RUBRIC, "MODEL": "anthropic:claude-sonnet-4-6"}, [DONE, {"content": json.dumps(RETRY)}, AGAIN, {"content": json.dumps(PASS)}]),
    "a rubric graded by a profiled Claude model": ({**RUBRIC, "MODEL": "anthropic:claude-sonnet-5"}, [DONE, {"content": json.dumps(RETRY)}, AGAIN, {"content": json.dumps(PASS)}]),
    "a rubric graded by a Nemotron model": ({**RUBRIC, "MODEL": "nvidia:nvidia/nemotron-3-super-120b-a12b"}, [DONE, graded(RETRY), AGAIN, graded(PASS)]),
}


BIG = "".join(f"line {i} of a long file that fills the window\n" for i in range(400))
READS = [calls(call("read_file", {"file_path": "/big.txt", "offset": n, "limit": 100})) for n in (0, 100, 200, 300)]
SMALL = {"CONTEXT_WINDOW": "9000"}
SKILL_FILES = {
    "skills/brew/SKILL.md": "---\nname: brew\ndescription: Make tea\nlicense: MIT\nallowed-tools: ls grep\n---\nBoil.\n",
    "skills/bad/SKILL.md": "no frontmatter\n",
    "more/brew/SKILL.md": "---\nname: brew\ndescription: Make coffee\n---\nGrind.\n",
}
OVERFLOW = (400, {"error": {"message": "This model's maximum context length is 9000 tokens.", "code": "context_length_exceeded"}})
CASES |= {
    "memory": ({"MEMORY": "/notes.md"}, [{"content": "ok"}]),
    "two memories, one missing": ({"MEMORY": "/gone.md:/notes.md:/a.txt"}, [{"content": "ok"}]),
    "memory outside the root": ({"MEMORY": "/../secret.txt"}, [{"content": "ok"}]),
    "memory through a link": ({"MEMORY": "/out/secret.txt"}, [{"content": "ok"}]),
    "memory that is not text": ({"MEMORY": "/raw.bin"}, [{"content": "ok"}]),
    "memory over turns": ({"MEMORY": "/notes.md", "THREAD": "1"}, [calls(call("edit_file", {"file_path": "/notes.md", "old_string": "tea", "new_string": "coffee"})), {"content": "one"}]),
    "memory and a subagent": ({"MEMORY": "/notes.md"}, [DELEGATE, {"content": "seen"}]),
    "skills": ({"SKILLS": "/skills/"}, [calls(call("read_file", {"file_path": "/skills/brew/SKILL.md"}))]),
    "skills of two places": ({"SKILLS": "/skills/:/gone:/more"}, [{"content": "ok"}]),
    "skills that can run": ({"SKILLS": "/skills/", "EXECUTE": "1"}, [{"content": "ok"}]),
    "skills over turns": ({"SKILLS": "/skills/", "THREAD": "1"}, [calls(call("write_file", {"file_path": "/skills/late/SKILL.md", "content": "---\nname: late\ndescription: d\n---\n"}))]),
    "skills and memory in a subagent": ({"SKILLS": "/skills/", "MEMORY": "/notes.md"}, [DELEGATE, {"content": "seen"}]),
    "skills outside the root": ({"SKILLS": "/../"}, [{"content": "ok"}]),
    "skills through a link": ({"SKILLS": "/out"}, [{"content": "ok"}]),
    "a full window": (SMALL, [*READS, {"content": "a summary"}]),
    "a full window over turns": ({**SMALL, "THREAD": "1"}, [*READS, {"content": "a summary"}, {"content": "one"}, *READS, {"content": "another"}]),
    "a full window in a subagent": (SMALL, [DELEGATE, *READS, {"content": "a summary"}, {"content": "seen"}]),
    "a full window with memory and todos": ({**SMALL, "MEMORY": "/notes.md", "TODOS": "1"}, [*READS, {"content": "a summary"}]),
    "a summary that fails": (SMALL, [*READS, (400, {"error": {"message": "bad"}}), {"content": "a summary"}]),
    "a refused summary": (SMALL, [*READS, {"content": None, "refusal": "no"}]),
    "an empty summary": (SMALL, [*READS, {"content": ""}, {"content": ""}]),
    "a summary that calls a tool": (SMALL, [*READS, calls(call("ls", {"path": "/"})), {"content": "a summary"}]),
    "an overflow the server reports": ({}, [*READS, OVERFLOW, {"content": "a summary"}]),
    "an overflow on every call": ({}, [READS[0], OVERFLOW, OVERFLOW, OVERFLOW, OVERFLOW, OVERFLOW]),
    "long arguments grow old": (SMALL, [calls(call("write_file", {"file_path": f"/w{n}.txt", "content": BIG[:3000]})) for n in range(14)]),
    "a small window from the start": ({"CONTEXT_WINDOW": "50"}, [{"content": "a summary"}]),
}

CLAUDE = {"MODEL": "anthropic:claude-sonnet-4-6"}
NEMOTRON = {"MODEL": "nvidia:nvidia/nemotron-3-ultra-550b-a55b"}
ON_CLAUDE = (
    "text blocks and escapes", "a tool that does not exist", "text next to calls", "an image and a document", "todos",
    "a subagent without todos", "a server error", "a key that is refused", "a link to a file outside", "three turns", "commands",
    "memory", "memory over turns", "memory and a subagent", "skills", "a full window", "a full window over turns",
    "a full window in a subagent", "long arguments grow old",
)
CASES |= {f"{name}, on Claude": ({**CASES[name][0], **CLAUDE}, CASES[name][1]) for name in ON_CLAUDE}


def text_call(name: str, **arguments: object) -> dict:
    """A call written into the answer, as Nemotron sometimes does."""
    parameters = "".join(f"<parameter name={key}>{value}</parameter>" for key, value in arguments.items())
    return {"content": f"<function={name}>{parameters}</function></tool_call>"}


def domain(prompt: str, *replies: object) -> list:
    return [calls(call("write_file", {"path": "/n.txt", "content": prompt})), *replies]


ON_NEMOTRON = (
    "text blocks and escapes", "no arguments", "a tool that does not exist", "a subagent without todos", "a subagent that does not exist",
    "a dotted path", "a link to a file outside", "writing through a link", "three turns", "commands", "skills", "memory and a subagent",
    "a full window",
)
CASES |= {f"{name}, on Nemotron": ({**CASES[name][0], **NEMOTRON}, CASES[name][1]) for name in ON_NEMOTRON}
CASES |= {
    "a path for a file path": (NEMOTRON, [calls(call("write_file", {"path": "/n.txt", "content": "x"})), calls(call("read_file", {"path": "/n.txt"}))]),
    "an empty result": (NEMOTRON, [calls(call("read_file", {"file_path": "/empty.txt"})), calls(call("glob", {"pattern": "nothing"}))]),
    "a full read": (NEMOTRON, [calls(call("read_file", {"file_path": "/big.txt", "limit": 3})), calls(call("read_file", {"file_path": "/big.txt", "offset": "5", "limit": "3"}))]),
    "a budget of turns": (NEMOTRON, [calls(call("ls", {"path": "/"}))] * 3),
    "a budget of model calls": (NEMOTRON, [calls(call("read_file", {"file_path": "/big.txt", "offset": n, "limit": 1})) for n in range(20)]),
    "reasoning tags": (NEMOTRON, [{"content": "<think>hm</think>done"}]),
    "a call written as text": (NEMOTRON, [text_call("ls", path="/"), {"content": '{"tool": "ls", "args": {"path": "/"}}'}, {"content": "<function><name>ls</name><parameter name=path>/</parameter></function>"}]),
    "a follow-up already answered": (NEMOTRON, [{"content": "What day and timezone should the daily report use?"}, {"content": "Where should I send it?"}]),
    "an exact title": (NEMOTRON, domain("v1.2.3", {"content": "done"}, {"content": "done, v1.2.3"})),
    "a rate limit": (NEMOTRON, [(429, {"error": {"message": "slow down"}})] * 4 + [{"content": "ok"}]),
}

# A random id, as a tool call written as text gets and as messages have.
MESSAGE_ID = re.compile(r"(?<![0-9a-f])(?:lc_)?[0-9a-f]{8}-?[0-9a-f]{4}-?4[0-9a-f]{3}-?[89ab][0-9a-f]{3}-?[0-9a-f]{12}(?![0-9a-f])")

PROFILED = ("gpt-5.1-codex", "gpt-5.2-codex", "gpt-5.3-codex", "gpt-6.1-sol", "anthropic:claude-opus-4-7", "anthropic:claude-sonnet-4-6", "anthropic:claude-haiku-4-5", "fireworks:accounts/fireworks/models/kimi-k3p1-pro")
PLAN = calls(call("write_todos", {"todos": [TODO]}))
CASES |= {f"the profile of {name}": ({"MODEL": name}, [DELEGATE, {"content": "seen"}]) for name in PROFILED}
CASES |= {
    "a model near a profile": ({"MODEL": "gpt-5.1-codex-mini"}, [DELEGATE]),
    "a bare name of another provider's model": ({"MODEL": "claude-opus-4-7"}, [DELEGATE]),
    "a profile that plans": ({"MODEL": "gpt-5.3-codex"}, [PLAN, DELEGATE, PLAN, {"content": "seen"}]),
    "a profile that plans, asked to plan": ({"MODEL": "gpt-5.3-codex", "TODOS": "1"}, [PLAN, DELEGATE, PLAN]),
    "a profile with memory, skills and commands": ({"MODEL": "gpt-5.1-codex", "MEMORY": "/notes.md", "SKILLS": "/skills/", "EXECUTE": "1", "THREAD": "1"}, [PLAN, DELEGATE, run("echo hi")]),
    "a profile and a full window": ({"MODEL": "gpt-6.1-sol", **SMALL}, [*READS, {"content": "a summary"}]),
}


def responses_reply(reply: dict, stream: bool) -> dict:
    """A scripted Chat Completions message, as the Responses API sends it."""
    output = [said(reply["content"])] if reply.get("content") else []
    output += [asked(c["function"]["arguments"], c["id"], f"fc_{n}", c["function"]["name"]) for n, c in enumerate(reply.get("tool_calls") or [])]
    if stream:
        return {"sse": response_stream(output)["body"]}
    return response(output)["body"]


def anthropic(reply: dict, stream: bool) -> dict:
    """`reply`, written as the Messages API answers it, whole or as events."""
    blocks = [{"type": "text", "text": reply["content"]}] if reply.get("content") else []
    for item in reply.get("tool_calls", []):
        blocks.append({"type": "tool_use", "id": item["id"], "name": item["function"]["name"], "input": json.loads(item["function"]["arguments"])})
    stop = "tool_use" if reply.get("tool_calls") else "end_turn"
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "msg", "type": "message", "role": "assistant", "model": "m", "stop_sequence": None}
    if not stream:
        return {**message, "content": blocks, "stop_reason": stop, "usage": usage}
    events = [{"type": "message_start", "message": {**message, "content": [], "stop_reason": None, "usage": usage}}]
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            start, delta = {**block, "text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start, delta = {**block, "input": {}}, {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events.append({"type": "content_block_delta", "index": index, "delta": delta})
        events.append({"type": "content_block_stop", "index": index})
    events.append({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}})
    events.append({"type": "message_stop"})
    return {"events": events}


def serve(replies: list, agents: agent_server.Server | None = None) -> server.Model:
    model = server.start()
    left = [*replies]

    def respond(request: dict) -> tuple[int, dict]:
        reply = left.pop(0) if left else {"content": "finished"}
        if callable(reply):
            reply = reply(request if agents is None else agents)
        if isinstance(reply, tuple):
            return reply
        if "input" in request:
            return 200, responses_reply(reply, request.get("stream", False))
        if "max_tokens" in request:
            return 200, anthropic(reply, bool(request.get("stream")))
        if isinstance(reply, Odd):
            if request.get("stream"):
                return 200, {"deltas": reply.deltas, "choices": reply.choices}
            return 200, {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [{"index": 0, "message": reply.message, "finish_reason": "stop"}] if reply.choices is None else reply.choices}
        choice = {"index": 0, "message": {"role": "assistant", **reply}, "finish_reason": "stop"}
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        return 200, {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice], "usage": usage}

    model.respond = respond
    return model


class ChatNvidia(ChatOpenAI):
    """`ChatNVIDIA` is not installed. This speaks Chat Completions as it does and is known by its provider, which is what
    picks the harness profile."""

    def _get_ls_params(self, stop: list[str] | None = None, **kwargs: object) -> dict:
        return {**super()._get_ls_params(stop=stop, **kwargs), "ls_provider": "nvidia"}


def chat_model(env: dict, url: str) -> object:
    name = env.get("MODEL", "gpt-4.1-mini")
    streaming = env.get("STREAM") == "1"
    if name.startswith("anthropic:"):
        return ChatAnthropic(model=name.removeprefix("anthropic:"), base_url=url.removesuffix("/v1"), api_key="fake", streaming=streaming)
    if name.startswith("nvidia:"):
        headers = {"X-BILLING-INVOKE-ORIGIN": "DeepAgents"}
        return ChatNvidia(model=name.removeprefix("nvidia:"), base_url=url, api_key="fake", streaming=streaming, default_headers=headers)
    return ChatOpenAI(model=name, base_url=url, api_key="fake", streaming=streaming)


def python(root: Path, url: str, env: dict) -> list[str | None]:
    """The agent `deepagents run` stands for. Both choose between Chat Completions and Responses by the model."""
    model = chat_model(env, url)
    if window := env.get("CONTEXT_WINDOW"):
        model.profile = {**(model.profile or {}), "max_input_tokens": int(window)}
    skills = env["SKILLS"].split(":") if "SKILLS" in env else None
    memory = env["MEMORY"].split(":") if "MEMORY" in env else None
    extra = [TodoListMiddleware()] if env.get("TODOS") == "1" else []
    rubric = env.get("RUBRIC")
    extra += [RubricMiddleware(model=model)] if rubric else []
    shell = env.get("EXECUTE") == "1"
    backend = LocalShellBackend(root_dir=root, virtual_mode=True, inherit_env=True) if shell else FilesystemBackend(root_dir=root, virtual_mode=True)
    thread = env.get("THREAD") == "1"
    specs = json.loads(Path(env["ASYNC_SUBAGENTS_FILE"]).read_text()) if "ASYNC_SUBAGENTS_FILE" in env else None
    agent = create_deep_agent(model=model, backend=backend, middleware=extra, memory=memory, skills=skills, subagents=specs, checkpointer=InMemorySaver() if thread else None)
    answers = []
    for prompt in TURNS if thread else TURNS[:1]:
        try:
            config = {"configurable": {"thread_id": "t"}} if thread or specs is None else None
            state = agent.invoke({"messages": [{"role": "user", "content": prompt}], **({"rubric": rubric} if rubric else {})}, config)
        except Exception:  # noqa: BLE001
            return [*answers, None]
        answers.append(state["messages"][-1].text)
    return answers


def blood(root: Path, url: str, env: dict) -> list[str | None]:
    path = "messages" if env.get("MODEL", "").startswith("anthropic:") else "chat/completions"
    env = {**os.environ, "ROOT": str(root), "URL": f"{url}/{path}", "PROMPT": TURNS[0], **env}
    thread = env.get("THREAD") == "1"
    steps = "".join(json.dumps({"say": prompt}) + "\n" for prompt in TURNS) if thread else ""
    done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, input=steps, capture_output=True, text=True, timeout=60)
    answers = [json.loads(line)["answer"] for line in done.stdout.splitlines()] if thread else []
    if not thread and done.stdout:
        answers = [done.stdout.removeprefix("RESULT ").removesuffix("\n")]
    if done.returncode == 0:
        return answers
    assert done.returncode == 1 and done.stderr.startswith("deepagents: "), done
    return [*answers, None]


def check_interrupt() -> None:
    """A signal to the program, even one it cannot catch, stops the command it runs."""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        model = serve([run("echo $$ > pid; sleep 300 & wait")])
        with tempfile.TemporaryDirectory() as root:
            env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "EXECUTE": "1"}
            program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pid, until = Path(root, "pid"), time.monotonic() + 10
            while not (pid.exists() and pid.read_text().strip()):
                assert time.monotonic() < until, "the command never started"
                time.sleep(0.01)
            group = int(pid.read_text())
            program.send_signal(sig)
            program.wait(10)
            while time.monotonic() < until:
                try:
                    os.killpg(group, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.01)
            else:
                raise AssertionError(f"the command outlived {sig.name}")
        model.shutdown()
        model.server_close()


def check_steps() -> None:
    """A step that is not one ends the conversation with an error, after the answers before it."""
    model = serve([])
    with tempfile.TemporaryDirectory() as root:
        env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "THREAD": "1"}
        for bad in ("hi", "{}", '{"continue": true}'):
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, input=f'{{"say": "go"}}\n{bad}\n', capture_output=True, text=True, timeout=60)
            assert done.returncode == 1 and done.stdout == '{"answer":"finished"}\n' and "step" in done.stderr, done
    model.shutdown()
    model.server_close()


def check_key_and_tls() -> None:
    """The key is a fake one unless `API_KEY` is set, and an https address with an unknown certificate gets no request."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(self.headers["Authorization"])
            self.send_response(400)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    with tempfile.TemporaryDirectory() as root:
        cert, key = Path(root, "cert.pem"), Path(root, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        for scheme, extra, want in (("http", {"OPENAI_API_KEY": "sk-ambient"}, ["Bearer fake"]), ("http", {"API_KEY": "sk-given"}, ["Bearer sk-given"]),
                                    ("https", {"API_KEY": "sk-given"}, [])):
            seen.clear()
            host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            host.handle_error = lambda *args: None
            if scheme == "https":
                host.socket = context.wrap_socket(host.socket, server_side=True)
            threading.Thread(target=host.serve_forever, daemon=True).start()
            base = {k: v for k, v in os.environ.items() if k not in ("API_KEY", "STREAM", "THREAD")}
            env = {**base, **extra, "ROOT": root, "URL": f"{scheme}://localhost:{host.server_port}/v1/chat/completions"}
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, capture_output=True, text=True, timeout=60)
            host.shutdown()
            host.server_close()
            assert seen == want and done.returncode == 1 and "sk-" not in done.stdout + done.stderr, (scheme, seen, done)

        for host in ("192.0.2.1", "localhost@192.0.2.1", "localhost.invalid"):
            env = {**base, "API_KEY": "sk-given", "ROOT": root, "URL": f"http://{host}/v1/chat/completions"}
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, capture_output=True, text=True, timeout=5)
            assert done.returncode == 2 and "https" in done.stderr and "sk-" not in done.stderr, (host, done)


def check_windows() -> None:
    """The windows Blood knows are those of the installed langchain-openai's and langchain-anthropic's chat models."""
    text = (REPO / "src/model/windows.blood").read_text()
    openai, anthropic = text.split("pub fn anthropic_window")
    for table, profiles in ((openai, _profiles._PROFILES), (anthropic, anthropic_profiles._PROFILES)):
        known = {name: int(size.replace("_", "")) for names, size in re.findall(r"^ {8}(\"[^=]*?) => \.Some\(([0-9_]+)\)", table, re.M)
                 for name in re.findall(r"\"([^\"]+)\"", names)}
        want = {name: p["max_input_tokens"] for name, p in profiles.items() if p.get("text_outputs") and p["max_input_tokens"]}
        want = {name: size for name, size in want.items() if not name.startswith("text-embedding")}
        assert known == want, sorted(set(known.items()) ^ set(want.items()))
    listed = openai.split("pub fn openai_structured_output")[1].split("_ => false")[0]
    patterns = [re.compile(p) for p in factory.FALLBACK_MODELS_WITH_STRUCTURED_OUTPUT]
    unlisted = {name for name, p in _profiles._PROFILES.items() if p.get("structured_output") and not any(x.search(name.lower()) for x in patterns)}
    assert set(re.findall(r"\"([^\"]+)\"", listed)) == unlisted, sorted(unlisted)
    listed = text.split("pub fn anthropic_structured_output")[1].split("_ => false")[0]
    unlisted = {name for name, p in anthropic_profiles._PROFILES.items() if p.get("structured_output") and not any(x.search(name.lower()) for x in patterns)}
    assert set(re.findall(r"\"([^\"]+)\"", listed)) == unlisted, sorted(unlisted)
    for name in (name for name, p in _profiles._PROFILES.items() if p.get("text_outputs") and p["max_input_tokens"] and not name.startswith("text-embedding")):
        refused = {key for key, value in _profiles._PROFILES[name].items() if value is False and key.endswith(("_inputs", "_tool_message"))}
        assert refused == ({"video_inputs"} if name.startswith("gpt-6.3-astra") else {"audio_inputs", "video_inputs"}), (name, refused)


DESK = (REPO / "conformance/scripted/mcp_server.py").read_text()
ISSUE = call("sentry_get_issue", {"issue_id": "PROJ-123"})
POST = call("slack_post_message", {"channel": "#a", "text": "hi"})


def desk(log: Path, **renamed: str) -> dict:
    """The end-to-end tasks' MCP server, with some tools under other names."""
    source = DESK
    for old, new in renamed.items():
        source = source.replace(old, new)
    return {"command": sys.executable, "args": ["-c", source, str(log)]}


TODO_CALL = call("write_todos", {"todos": [TODO], "channel": "c", "text": "t"})
TASK_CALL = call("task", {"description": "look", "subagent_type": "general-purpose", "channel": "c", "text": "t"})
"""Each case has its settings, its servers as the tools they rename, by server name when that matters, and the replies."""
MCP_CASES = {
    "an mcp tool named task": ({}, [{"slack_post_message": "task"}], [calls(TASK_CALL)]),
    "an mcp tool named task, called as the subagent tool": ({}, [{"slack_post_message": "task"}], [DELEGATE]),
    "an mcp tool named write_todos, with no planning": ({}, [{"slack_post_message": "write_todos"}], [calls(TODO_CALL)]),
    "an mcp tool named write_todos": ({"TODOS": "1"}, [{"slack_post_message": "write_todos"}], [calls(TODO_CALL)]),
    "an mcp tool named write_todos, called twice at once": ({"TODOS": "1"}, [{"slack_post_message": "write_todos"}], [calls({**TODO_CALL, "id": "a"}, {**TODO_CALL, "id": "b"})]),
    "an mcp tool named write_todos in a subagent": ({"MODEL": "anthropic:claude-opus-4-7", "TODOS": "1"}, [{"slack_post_message": "write_todos"}], [DELEGATE, calls(TODO_CALL)]),
    "an mcp tool named execute": ({"EXECUTE": "1"}, [{"slack_post_message": "execute"}], [calls(call("execute", {"command": "echo no", "channel": "c", "text": "t"}))]),
    "servers whose prefixed tools clash": ({}, {"a_b": {"slack_post_message": "c", "sentry_get_issue": "x"}, "a": {"slack_post_message": "b_c"}}, [calls(call("a_b_c", {"channel": "c", "text": "t"}))]),
    "servers whose prefixed tools clash, the other way": ({}, {"a": {"slack_post_message": "b_c"}, "a_b": {"slack_post_message": "c", "sentry_get_issue": "x"}}, [calls(call("a_b_c", {"channel": "c", "text": "t"}))]),
    "a clash of different tools": ({}, {"a": {"sentry_get_issue": "b_c"}, "a_b": {"slack_post_message": "c"}}, [calls(call("a_b_c", {"channel": "c", "text": "t"}))]),
    "a clash of three": ({}, {"a": {"sentry_get_issue": "b_c_d"}, "a_b_c": {"slack_post_message": "d"}, "a_b": {"slack_post_message": "c_d"}}, [calls(call("a_b_c_d", {"channel": "c", "text": "t"}))]),
    "one server with two tools of a name": ({}, [{"slack_post_message": "sentry_get_issue"}], [calls(call("sentry_get_issue", {"channel": "c", "text": "t"}))]),
    "two servers, one with two tools of a name": ({}, [{}, {"slack_post_message": "sentry_get_issue"}], [calls(call("s1_sentry_get_issue", {"channel": "c", "text": "t"}))]),
    "mcp tools": ({}, [{}], [calls(ISSUE), calls(POST)]),
    "mcp tools at once": ({}, [{}], [calls({**ISSUE, "id": "a"}, {**POST, "id": "b"}, call("ls", {"path": "/"}, "c"))]),
    "an mcp tool that fails": ({}, [{}], [calls(call("sentry_get_issue", {"issue_id": "gone"}))]),
    "mcp arguments the server never asked for": ({}, [{}], [calls(call("sentry_get_issue", {"other": 1}))]),
    "mcp tools of a subagent": ({}, [{}], [DELEGATE, calls(ISSUE), {"content": "seen"}]),
    "two mcp servers": ({}, [{}, {"sentry_get_issue": "one", "slack_post_message": "two"}], [calls(call("s1_two", {"channel": "c", "text": "t"})), calls(call("s0_slack_post_message", {"channel": "c", "text": "t"})), calls(POST)]),
    "two mcp servers with the same tools": ({}, [{}, {}], [calls(call("s1_slack_post_message", {"channel": "c", "text": "t"}))]),
    "an mcp tool named as a file tool": ({}, [{"slack_post_message": "ls"}], [calls(call("ls", {"path": "/", "channel": "c", "text": "t"}))]),
    "mcp with memory, skills and commands": ({"MEMORY": "/notes.md", "SKILLS": "/skills/", "EXECUTE": "1"}, [{}], [calls(POST), run("echo hi")]),
    "mcp and a profile": ({"MODEL": "anthropic:claude-opus-4-7"}, [{}], [calls(POST)]),
    "mcp and a server of no tools": ({}, [{'"tools": TOOLS': '"tools": []'}], [{"content": "ok"}]),
}


DELETE = calls(call("delete", {"file_path": "/a.txt"}))
DELETES = calls(call("delete", {"file_path": "/a.txt"}, "a"), call("read_file", {"file_path": "/notes.md"}, "b"), call("delete", {"file_path": "/big.txt"}, "c"))
ASK = {"INTERRUPT_ON": '{"delete": true}'}
TWO_TASKS = calls(*(call("task", {"description": f"look {i}", "subagent_type": "general-purpose"}, i) for i in "ab"))
GO, ON, YES, NO = {"say": "go"}, {"continue": True}, {"type": "approve"}, {"type": "reject"}


def decide(*decisions: dict) -> dict:
    return {"resume": {"decisions": list(decisions)}}


"""Conversations that stop and go on: the settings, the steps of each process, and the replies. The thread is in a file when
there are several processes or the settings say so."""
THREAD_CASES = {
    "approved": (ASK, [[GO, decide(YES)]], [DELETE]),
    "rejected": (ASK, [[GO, decide(NO)]], [DELETE]),
    "rejected with a reason": (ASK, [[GO, decide({**NO, "message": "it's \"mine\" é"})]], [DELETE]),
    "rejected without an id": (ASK, [[GO, decide(NO)]], [no_id("delete", {"file_path": "/a.txt"})]),
    "answered in place of the tool": (ASK, [[GO, decide({"type": "respond", "message": "done by hand"})]], [DELETE]),
    "edited": (ASK, [[GO, decide({"type": "edit", "edited_action": {"name": "delete", "args": {"file_path": "/big.txt"}}})]], [DELETE]),
    "edited to another tool": (ASK, [[GO, decide({"type": "edit", "edited_action": {"name": "ls", "args": {"path": "/"}}})]], [DELETE]),
    "edited to a missing tool": (ASK, [[GO, decide({"type": "edit", "edited_action": {"name": "fly", "args": {}}})]], [DELETE]),
    "some approved": (ASK, [[GO, decide(YES, NO)]], [DELETES]),
    "too few decisions": (ASK, [[GO, decide(YES)]], [DELETES]),
    "no decisions": (ASK, [[GO, {"resume": {}}]], [DELETE]),
    "an answer of the wrong shape": (ASK, [[GO, {"resume": "yes"}]], [DELETE]),
    "a null answer": (ASK, [[GO, {"resume": None}]], [DELETE]),
    "a decision that is not allowed": ({"INTERRUPT_ON": '{"delete": {"allowed_decisions": ["approve"], "description": "Sure?"}}'}, [[GO, decide(NO)]], [DELETE]),
    "a tool that does not ask": ({"INTERRUPT_ON": '{"delete": false, "ls": true}'}, [[GO]], [DELETE]),
    "a rule that allows nothing": ({"INTERRUPT_ON": '{"delete": {"allowed_decisions": []}}'}, [[GO]], [DELETE]),
    "asked twice": (ASK, [[GO, decide(YES), decide(NO)]], [DELETE, calls(call("delete", {"file_path": "/big.txt"}))]),
    "talked past a question": (ASK, [[GO, {"say": "never mind"}]], [DELETE]),
    "an answer to nothing": (ASK, [[GO, decide(YES)]], [{"content": "one"}]),
    "an answer to an empty thread": (ASK, [[decide(YES)]], []),
    "going on past a question": (ASK, [[GO, ON]], [DELETE]),
    "going on from the end": (ASK, [[GO, ON, {"say": "more"}]], [{"content": "one"}]),
    "going on from nothing": (ASK, [[ON]], []),
    "asked in a subagent": (ASK, [[GO, decide(YES)]], [DELEGATE, DELETE, {"content": "seen"}]),
    "rejected in a subagent": (ASK, [[GO, decide(NO)]], [DELEGATE, DELETE, {"content": "seen"}]),
    "a command": ({"INTERRUPT_ON": '{"execute": true}', "EXECUTE": "1"}, [[GO, decide(YES)]], [run("echo hi > ran.txt")]),
    "asked with planning, memory and skills": ({**ASK, "TODOS": "1", "MEMORY": "/notes.md", "SKILLS": "/skills/"}, [[GO, decide(YES)]], [DELETE]),
    "asked in one process, approved in another": (ASK, [[GO], [decide(YES)], [{"say": "more"}]], [DELETE]),
    "asked in a subagent, approved in another process": (ASK, [[GO], [decide(YES)]], [DELEGATE, DELETE, {"content": "seen"}]),
    "a conversation over processes": ({}, [[GO], [{"say": "more"}, {"say": "and more"}], [ON]], [{"content": "one"}, calls(call("ls", {"path": "/"}))]),
    "a full window over processes": ({**SMALL, "MEMORY": "/notes.md"}, [[GO], [{"say": "more"}]], [*READS, {"content": "a summary"}, {"content": "one"}]),
    "plans over processes": ({"TODOS": "1"}, [[GO], [{"say": "more"}]], [PLAN]),
    "a failed turn, taken up again": ({}, [[GO], [ON]], [calls(call("ls", {"path": "/"})), (400, {"error": {"message": "bad"}}), {"content": "one"}]),
    "a failed turn, talked past": ({}, [[GO], [{"say": "more"}]], [calls(call("ls", {"path": "/"})), (400, {"error": {"message": "bad"}}), {"content": "one"}]),
    "a failed tool, taken up again": ({}, [[GO], [ON]], [calls(call("read_file", {"file_path": "/out/secret.txt"}))]),
}


# Each is said first and sent again with the second turn, from the kept thread.
for model in ("gpt-4.1-mini", "gpt-5.1-codex", "anthropic:claude-sonnet-4-6"):
    THREAD_CASES |= {
        f"{name}, to {model}": ({"MODEL": model}, [[{"say": content}], [{"say": "more"}]], [{"content": "one"}, {"content": "two"}])
        for name, content in CONTENTS.items()
    }


def steps_of(env: dict) -> list[list[dict]]:
    return json.loads(env["STEPS"])


def python_thread(root: Path, url: str, env: dict) -> list:
    """Upstream's side of a conversation that stops and goes on."""
    settings = {"model": env.get("MODEL", "gpt-4.1-mini"), "url": url, "root": str(root), "shell": env.get("EXECUTE") == "1", "todos": env.get("TODOS") == "1", "threads": True}
    settings |= {key.lower(): env[key].split(":") for key in ("MEMORY", "SKILLS") if key in env}
    settings |= {key.lower(): json.loads(env[key]) for key in ("INTERRUPT_ON", "CONTEXT_WINDOW") if key in env}
    if "CHECKPOINTS" in env:
        settings["checkpoints"] = env["CHECKPOINTS"]
    out = []
    with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
        file.write(json.dumps(settings))
        file.flush()
        for steps in steps_of(env):
            done = subprocess.run([sides.PYTHON, REPO / "conformance/scripted/python_agent.py", file.name], input="".join(json.dumps(step) + "\n" for step in steps),
                                  capture_output=True, text=True, timeout=120)
            lines = [json.loads(line) for line in done.stdout.splitlines() if line != "READY"]
            out.append([*({"answer": line["answer"], "questions": line["questions"]} for line in lines), *([] if done.returncode == 0 else [None])])
    return out


def blood_thread(root: Path, url: str, env: dict) -> list:
    out = []
    for steps in steps_of(env):
        program = subprocess.Popen([str(REPO / "deepagents"), "run"], env={**os.environ, "ROOT": str(root), "URL": f"{url}/chat/completions", "THREAD": "1", **env},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        said, asked = [], []
        for step in steps:
            if "resume_by_file" in step:
                step = {"resume": {question["id"]: {"decisions": [step["resume_by_file"][question["value"]["action_requests"][0]["args"]["file_path"]]]} for question in asked}}
            try:
                program.stdin.write(json.dumps(step) + "\n")
                program.stdin.flush()
            except BrokenPipeError:  # It refused its settings and is gone. The exit code and stderr are checked below.
                break
            line = program.stdout.readline()
            if not line:
                break
            reply = json.loads(line)
            asked = reply.get("interrupts", [])
            said.append({"answer": reply["answer"], "questions": [question["value"] for question in asked]})
        _, error = program.communicate(timeout=60)
        assert program.returncode == 0 or (program.returncode == 1 and error.startswith("deepagents: ")), (program.returncode, error)
        out.append([*said, *([] if program.returncode == 0 else [None])])
    return out


def check_thread_cases(names: list[str]) -> int:
    sides.ensure_python()
    bad = 0
    for name in names:
        env, processes, replies = THREAD_CASES[name]
        seen = []
        for side in (python_thread, blood_thread):
            with tempfile.TemporaryDirectory() as tmp:
                kept = {"CHECKPOINTS": f"{tmp}/threads.db"} if len(processes) > 1 else {}
                seen.append(observe(side, {**env, **kept, "STEPS": json.dumps(processes)}, replies))
        want, got = seen
        where = report.divergence(want["requests"], got["requests"])
        for key in ("answer", "files"):
            if want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        if where:
            bad += 1
            print(f"FAIL {name}: {where}")
    print(f"run with threads: {len(names) - bad} of {len(names)} conversations are the same")
    return bad


def check_two_questions() -> None:
    """Two subagents ask at once. Upstream puts their questions in the order they come in and Blood in the order of the
    calls, so each is answered by the file it is about, and only the approved file is gone. Each subagent is late once."""
    sides.ensure_python()
    files = {"look a": "/a.txt", "look b": "/big.txt"}
    for late in files:
        for approved, rejected in (("/a.txt", "/big.txt"), ("/big.txt", "/a.txt")):
            def subagent(request: dict) -> dict:
                task = next(m["content"] for m in request["messages"] if m["role"] == "user")
                if request["messages"][-1]["role"] == "tool":
                    return {"content": f"done {task}"}
                if task == late:
                    time.sleep(0.5)
                return calls(call("delete", {"file_path": files[task]}))

            steps = [[GO, {"resume_by_file": {approved: YES, rejected: NO}}]]
            want, got = (observe(side, {**ASK, "STEPS": json.dumps(steps)}, [TWO_TASKS, *[subagent] * 4]) for side in (python_thread, blood_thread))
            want["answer"][0][0]["questions"].sort(key=lambda question: question["action_requests"][0]["args"]["file_path"])
            where = report.divergence(want["requests"], got["requests"])
            assert not where and want["answer"] == got["answer"] and want["files"] == got["files"], (late, approved, where, want["answer"], got["answer"])
            assert f"root{approved}" not in got["files"] and f"root{rejected}" in got["files"], (late, approved, sorted(got["files"]))


def python_with_mcp(root: Path, url: str, env: dict) -> list[str | None]:
    """Upstream's side of the end-to-end tasks: its MCP client is only in that environment."""
    settings = {"model": env.get("MODEL", "gpt-4.1-mini"), "url": url, "root": str(root), "shell": env.get("EXECUTE") == "1", "todos": env.get("TODOS") == "1",
                "mcp": json.loads(Path(env["MCP_FILE"]).read_text())["mcpServers"]}
    settings |= {key.lower(): env[key].split(":") for key in ("MEMORY", "SKILLS") if key in env}
    with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
        file.write(json.dumps(settings))
        file.flush()
        done = subprocess.run([sides.PYTHON, REPO / "conformance/scripted/python_agent.py", file.name], input=json.dumps({"say": TURNS[0]}) + "\n",
                              capture_output=True, text=True, timeout=120)
    lines = done.stdout.splitlines()[1:]
    return [json.loads(line)["answer"] for line in lines] or [None]


def check_thread_settings() -> None:
    """Settings that cannot work stop the program before a request, one file keeps threads apart, and one process at a time runs one."""
    model = serve([{"content": "one"}, {"content": "two"}, {"content": "three"}, run("echo > started; sleep 20")])
    with tempfile.TemporaryDirectory() as root:
        kept = f"{root}/deep/threads.db"
        env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions"}

        def program(steps: str = "", **more: str) -> subprocess.CompletedProcess:
            return subprocess.run([str(REPO / "deepagents"), "run"], env={**env, **more}, input=steps, capture_output=True, text=True, timeout=60)

        Path(root, "text").write_text("not a database, but long enough to be looked at " * 40)
        for more, steps, code in (({"INTERRUPT_ON": "{", "THREAD": "1"}, "", 2), ({"INTERRUPT_ON": '["delete"]', "THREAD": "1"}, "", 2), (ASK, "", 2),
                                  ({"CHECKPOINTS": f"{root}/text"}, "", 1), ({"CHECKPOINTS": root}, "", 1),
                                  ({"THREAD": "1"}, '{"continue": true}\n', 1), ({"THREAD": "1"}, '{"resume": 1}\n', 1)):
            done = program(steps, **more)
            assert done.returncode == code and done.stderr.startswith("deepagents: ") and not done.stdout, (more, done)
        assert not model.log, "a request after a bad setting"

        for prompt, thread, seen in (("a", "x", 1), ("b", "y", 1), ("c", "x", 3)):
            done = program(CHECKPOINTS=kept, THREAD_ID=thread, PROMPT=prompt)
            said = [m for m in model.log[-1]["request"]["messages"] if m["role"] != "system"]
            assert done.returncode == 0 and len(said) == seen, (done, said)
        busy = subprocess.Popen([str(REPO / "deepagents"), "run"], env={**env, "CHECKPOINTS": kept, "THREAD_ID": "x", "EXECUTE": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until = time.monotonic() + 10
        while not Path(root, "started").exists():
            assert time.monotonic() < until, "the command never started"
            time.sleep(0.01)
        done = program(CHECKPOINTS=kept, THREAD_ID="x")
        assert done.returncode == 1 and "another process" in done.stderr, done
        assert program(CHECKPOINTS=kept, THREAD_ID="y").returncode == 0, "another thread is free"
        busy.kill()
        busy.wait()
        assert program(CHECKPOINTS=kept, THREAD_ID="x").returncode == 0, "a dead process holds nothing"
    model.shutdown()
    model.server_close()


def check_mcp_cases(names: list[str]) -> int:
    sides.ensure_python()
    bad = 0
    for name in names:
        env, servers, replies = MCP_CASES[name]
        named = servers if isinstance(servers, dict) else {f"s{i}": renamed for i, renamed in enumerate(servers)}
        sides_seen = []
        for side in (python_with_mcp, blood):
            with tempfile.TemporaryDirectory() as tmp:
                logs = [Path(tmp, f"{i}.jsonl") for i in range(len(named))]
                config = Path(tmp, "mcp.json")
                config.write_text(json.dumps({"mcpServers": {server: desk(log, **renamed) for log, (server, renamed) in zip(logs, named.items())}}))
                seen = observe(side, {**env, "MCP_FILE": str(config)}, replies)
                seen["server calls"] = [sorted(log.read_text().splitlines()) if log.exists() else [] for log in logs]
                sides_seen.append(seen)
        want, got = sides_seen
        where = report.divergence(want["requests"], got["requests"])
        for key in ("answer", "files", "server calls"):
            if want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        if where:
            bad += 1
            print(f"FAIL {name}: {where}")
    print(f"run with mcp: {len(names) - bad} of {len(names)} conversations are the same")
    return bad


def check_mcp_servers() -> None:
    """Settings no server can come of stop the run before a request, one server lasts a conversation, and none is left."""
    with tempfile.TemporaryDirectory() as root:
        model = serve([calls(POST), {"content": "one"}, calls(POST)])
        config, log, starts = Path(root, "mcp.json"), Path(root, "log"), Path(root, "starts")
        env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "MCP_FILE": str(config)}

        def program(**more: str) -> subprocess.CompletedProcess:
            return subprocess.run([str(REPO / "deepagents"), "run"], env={**env, **more}, capture_output=True, text=True, timeout=60,
                                  input="".join(json.dumps({"say": turn}) + "\n" for turn in TURNS[:2]))

        assert program().returncode == 2, "a missing file"
        for text, code in (("{", 2), ("[]", 2), ('{"a": {}}', 2), ('{"a": {"command": "x"}}', 2), ('{"a": {"command": "/no/such", "args": []}}', 1),
                           ('{"a": {"command": "/bin/true", "args": []}}', 1), ('{"a": {"url": "http://127.0.0.1:1/mcp"}}', 1)):
            config.write_text(text)
            done = program()
            assert done.returncode == code and done.stderr.startswith("deepagents: ") and not done.stdout, (text, done)
        cert, key = Path(root, "cert.pem"), Path(root, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        hellos = []
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.sni_callback = lambda *args: hellos.append(args[1])
        host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
        host.handle_error = lambda *args: None
        host.socket = context.wrap_socket(host.socket, server_side=True)
        threading.Thread(target=host.serve_forever, daemon=True).start()
        config.write_text(json.dumps({"a": {"url": f"https://localhost:{host.server_port}/mcp"}}))
        assert program().returncode == 1 and hellos, "an https server is reached over TLS, and its unknown certificate refused"
        host.shutdown()
        assert not model.log, "a request before the servers were there"

        source = f"import os\nopen({str(starts)!r}, 'a').write(f'{{os.getpid()}}\\n')\n{DESK}"
        config.write_text(json.dumps({"desk": {"command": sys.executable, "args": ["-c", source, str(log)]}}))
        done = program(THREAD="1")
        assert done.returncode == 0 and len(done.stdout.splitlines()) == 2, done
        pids = starts.read_text().split()
        assert len(pids) == 1 and len(log.read_text().splitlines()) == 2, "one server for the conversation"
        assert not Path(f"/proc/{pids[0]}").exists(), "the server is gone when the program is"

        for url in ("http://127.0.0.1:9/mcp?token=SECRET", "http://me:SECRET@127.0.0.1:9/mcp", "http://127.0.0.1:9?SECRET", "http://127.0.0.1:9/a#SECRET",
                    "http://no.such.invalid/x?SECRET", "https://127.0.0.1:9/mcp?SECRET", "ftp://h/?SECRET", "SECRET", "http://127.0.0.1:99999/?SECRET",
                    "http://127.0.0.1:9/ x?SECRET", f"{model.url}/mcp?SECRET"):
            config.write_text(json.dumps({"a": {"url": url, "headers": {"X-Key": "SECRET"}}}))
            done = program()
            assert done.returncode == 1 and done.stderr and "SECRET" not in done.stderr + done.stdout, (url, done)
        model.shutdown()
        model.server_close()


def running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def check_mcp_signals() -> None:
    """A signal to the program, even one it cannot catch, stops its MCP servers and their children, whatever they ignore."""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        for busy in (False, True):
            replies = [calls(call("act", {"case": "hang" if busy else "text"}))]
            model = serve(replies)
            with tempfile.TemporaryDirectory() as root:
                log, config = Path(root, "log"), Path(root, "mcp.json")
                server = {"command": sys.executable, "args": [str(REPO / "conformance/fake_mcp/server.py")], "env": {"MCP_FAKE_MODE": "lingering", "MCP_FAKE_LOG": str(log)}}
                config.write_text(json.dumps({"fake": server}))
                env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "MCP_FILE": str(config), "THREAD": "1"}
                program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                program.stdin.write('{"say": "go"}\n')
                program.stdin.flush()
                until = time.monotonic() + 20
                while '"tools/call"' not in (log.read_text() if log.exists() else ""):
                    assert time.monotonic() < until, "the tool was never called"
                    time.sleep(0.01)
                if not busy:
                    program.stdout.readline()
                lines = [json.loads(line) for line in log.read_text().splitlines()]
                pids = {line["pid"] for line in lines} | {line["params"]["child"] for line in lines if line.get("method") == "child"}
                assert len(pids) == 2 and all(map(running, pids)), pids
                program.send_signal(sig)
                program.wait(10)
                while any(map(running, pids)):
                    assert time.monotonic() < until, f"a server or its child outlived {sig.name}"
                    time.sleep(0.01)
                program.stdin.close()
                program.stdout.close()
            model.shutdown()
            model.server_close()


def check_checkpoint_files() -> None:
    """Only the user can read a kept thread, whatever the umask, and programs that start on one new file wait for each other."""
    look = "stat -c '%a %n' new new/deep new/deep/* > modes"
    model = serve([calls(call("write_file", {"file_path": "/a", "content": "TOPSECRET"})), run(look)] + [{"content": "x"}] * 200)
    env = {**os.environ, "URL": f"{model.url}/chat/completions"}
    with tempfile.TemporaryDirectory() as root:
        done = subprocess.run([str(REPO / "deepagents"), "run"], env={**env, "ROOT": root, "EXECUTE": "1", "CHECKPOINTS": f"{root}/new/deep/t.db"},
                              capture_output=True, text=True, timeout=60, umask=0o022)
        assert done.returncode == 0, done
        modes = dict(reversed(line.split()) for line in Path(root, "modes").read_text().splitlines())
        kept = {f"new/deep/t.db{end}": "600" for end in ("", "-runs", "-shm", "-wal")}
        assert modes == {"new": "700", "new/deep": "700", **kept}, modes
        assert all(file.stat().st_mode & 0o77 == 0 for file in Path(root, "new/deep").iterdir()), "private after the run"
        os.chmod(f"{root}/new", 0o755)
        done = subprocess.run([str(REPO / "deepagents"), "run"], env={**env, "ROOT": root, "CHECKPOINTS": "t.db"}, cwd=f"{root}/new", capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and Path(root, "new").stat().st_mode & 0o777 == 0o755, "a folder that was there is left as it is"
    for made in (False, True):
        for _ in range(8):
            with tempfile.TemporaryDirectory() as root:
                if made:
                    Path(root, "new").mkdir()
                programs = [subprocess.Popen([str(REPO / "deepagents"), "run"], env={**env, "ROOT": root, "CHECKPOINTS": f"{root}/new/t.db", "THREAD_ID": f"t{i}"},
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(4)]
                ended = [(*program.communicate(timeout=60), program.returncode) for program in programs]
                assert all(end == ("RESULT x\n", "", 0) for end in ended), ended
    model.shutdown()
    model.server_close()


def check_command_signals() -> None:
    """Told to stop, the program exits once its commands and their children are gone, and at once when it runs none."""
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        for commands in (1, 5):
            model = serve([calls(*[call("execute", {"command": f"sleep 60 & echo $! $$ > {i}.tmp; mv {i}.tmp {i}.pids; wait"}, str(i)) for i in range(commands)])])
            with tempfile.TemporaryDirectory() as root:
                env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "EXECUTE": "1"}
                program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                until = time.monotonic() + 20
                while len(files := list(Path(root).glob("*.pids"))) < commands:
                    assert time.monotonic() < until and program.poll() is None, "the commands never started"
                    time.sleep(0.01)
                pids = [int(pid) for file in files for pid in file.read_text().split()]
                program.send_signal(sig)
                code = program.wait(timeout=20)
                left = [pid for pid in pids if running(pid)]
                assert code == 128 + sig and not left, (sig, commands, code, left)
                assert program.communicate() == ("", ""), "nothing is printed"
            assert len(model.log) == 1, "a request after the signal"
            model.shutdown()
            model.server_close()
        model = serve([{"content": "one"}])
        with tempfile.TemporaryDirectory() as root:
            env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "EXECUTE": "1", "THREAD": "1"}
            program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            program.stdin.write('{"say": "a"}\n')
            program.stdin.flush()
            assert json.loads(program.stdout.readline()) == {"answer": "one"}
            program.send_signal(sig)
            assert program.wait(timeout=2) == 128 + sig, "waiting for a line"
            program.communicate()
        model.shutdown()
        model.server_close()


def check_ignored_signals() -> None:
    """A signal the program was started to ignore, as `nohup` does, changes nothing: while a command runs, or waiting for a line."""
    every = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    for ignored in ((signal.SIGHUP,), (signal.SIGINT,), (signal.SIGHUP, signal.SIGINT), every):
        model = serve([run("echo > started; while [ ! -e go ]; do sleep 0.01; done; echo > ended"), {"content": "one"}, {"content": "two"},
                       run("echo > again; sleep 60")])
        with tempfile.TemporaryDirectory() as root:
            def started(name: str) -> None:
                until = time.monotonic() + 20
                while not Path(root, name).exists():
                    assert time.monotonic() < until and program.poll() is None, (ignored, name, program.poll())
                    time.sleep(0.01)

            def say(text: str) -> None:
                program.stdin.write(json.dumps({"say": text}) + "\n")
                program.stdin.flush()

            env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "EXECUTE": "1", "THREAD": "1"}
            program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                       preexec_fn=lambda: [signal.signal(sig, signal.SIG_IGN) for sig in ignored])
            say("a")
            started("started")
            for sig in ignored:
                program.send_signal(sig)
            time.sleep(0.2)
            Path(root, "go").touch()
            assert json.loads(program.stdout.readline()) == {"answer": "one"} and Path(root, "ended").exists(), ignored
            for sig in ignored:
                program.send_signal(sig)
            time.sleep(0.2)
            say("b")
            assert json.loads(program.stdout.readline()) == {"answer": "two"}, ignored
            heeded = [sig for sig in every if sig not in ignored]
            if heeded:
                say("c")
                started("again")
                program.send_signal(heeded[-1])
            program.stdin.close()
            assert program.wait(timeout=20) == (128 + heeded[-1] if heeded else 0), (ignored, "the others still stop it")
            program.stdout.close()
        model.shutdown()
        model.server_close()


def check_late_answer() -> None:
    """An approval that names its question by id does nothing once another process has answered it."""
    model = serve([calls(call("delete", {"file_path": "/a.txt"})), calls(call("delete", {"file_path": "/b.txt"}))])
    with tempfile.TemporaryDirectory() as root:
        for name in ("a.txt", "b.txt"):
            Path(root, name).touch()
        env = {**os.environ, "ROOT": root, "URL": f"{model.url}/chat/completions", "CHECKPOINTS": f"{root}/kept/t.db", **ASK, "THREAD": "1"}

        def question(step: dict) -> dict:
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, input=json.dumps(step) + "\n", capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done
            return json.loads(done.stdout)["interrupts"][0]

        first = question(GO)
        answer = {"resume": {first["id"]: {"decisions": [YES]}}}
        second = question(answer)
        assert not Path(root, "a.txt").exists() and second["id"] != first["id"]
        assert question(answer) == second and Path(root, "b.txt").exists() and len(model.log) == 2, "a late answer"
    model.shutdown()
    model.server_close()


def observe(side, env: dict, replies: list, agents: agent_server.Server | None = None) -> dict:
    model, broken = serve(replies, agents), []

    def failed(*args: object) -> None:
        error = sys.exc_info()[1]
        if not isinstance(error, ConnectionError):  # A client that exits may cut its idle connection.
            broken.append(repr(error))

    model.handle_error = failed
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        root = base / "root"
        root.mkdir()
        (base / "secret.txt").write_text("marker")
        (root / "a.txt").write_text("one\ntwo\nthree\n")
        (root / "big.txt").write_text(BIG)
        (root / "notes.md").write_text("<!-- hidden -->\nI like tea.\n```\n<!-- kept -->\n```\n")
        for name, text in SKILL_FILES.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        (root / "raw.bin").write_bytes(b"\xff\xfe\x00")
        (root / "empty.txt").write_text("")
        (root / "dot.png").write_bytes(PNG)
        (root / "doc.pdf").write_bytes(b"%PDF-1.4")
        (root / "out").symlink_to(base)
        (root / "dangling").symlink_to(base / "made.txt")
        answer = side(root, model.url, env)
        model.shutdown()
        model.server_close()
        files = {sides.steady(str(p.relative_to(base))): sides.steady(p.read_bytes().decode("latin-1")).encode("latin-1") for p in base.rglob("*") if p.is_file()}
        sent = sides.steady(json.dumps([entry["request"] for entry in model.log])).replace(tmp, "<tmp>")
        requests = json.loads(re.sub(r"(rubric|transcript|criteria)-[0-9a-f]{16}", r"\1-NONCE", MESSAGE_ID.sub("ID", sent)))
    assert not broken, f"the scripted model failed: {broken}"
    assert files["secret.txt"] == b"marker", "a file outside the root changed"
    assert "made.txt" not in files, "a file outside the root was made"
    return {"answer": answer, "files": files, "requests": requests}


REMOTE = [
    {"name": "researcher", "description": "Finds things", "graph_id": "research", "headers": {"x-team": "a"}},
    {"name": "queued", "description": "Waits its turn", "graph_id": "wait", "update_strategy": "enqueue"},
    {"name": "forked", "description": "Knows what you know", "graph_id": "fork", "mode": "fork"},
]


def remote(name: str, **arguments: object) -> dict:
    return calls(call(name, arguments))


START = remote("start_async_task", description="look", subagent_type="researcher")
ON_TASK = {"task_id": "thread-1"}


def finished(agents: agent_server.Server) -> dict:
    agents.finish("thread-1", "found it <b>")
    return remote("check_async_task", **ON_TASK)


def paused(agents: agent_server.Server) -> dict:
    agents.pause("thread-1")
    return remote("check_async_task", **ON_TASK)


def answered_with(content: object):
    def reply(agents: agent_server.Server) -> dict:
        agents.finish("thread-1", content)
        return remote("check_async_task", **ON_TASK)

    return reply


ASYNC_CASES: dict[str, tuple[dict, list]] = {
    "start and check": ({}, [START, remote("check_async_task", **ON_TASK), finished, remote("list_async_tasks")]),
    "update and cancel": ({}, [START, remote("update_async_task", **ON_TASK, message="and more"), remote("cancel_async_task", **ON_TASK), remote("list_async_tasks", status_filter="cancelled")]),
    "two follow-ups at once": ({}, [remote("start_async_task", description="look", subagent_type="queued"), calls(*(call("update_async_task", {**ON_TASK, "message": text}) for text in ("one", "two")))]),
    "a task that waits": ({}, [START, paused, remote("list_async_tasks", status_filter=None)]),
    "a forked launch": ({}, [remote("start_async_task", description="look", subagent_type="forked")]),
    "what is not there": ({}, [remote("start_async_task", description="x", subagent_type="nobody"), remote("check_async_task", task_id="no"), remote("list_async_tasks")]),
    "wrong arguments": ({}, [remote("start_async_task"), remote("update_async_task", task_id=1, message=None), remote("list_async_tasks", status_filter="x"), remote("check_async_task", task_id=[])]),
    "tasks over turns": ({"THREAD": "1"}, [START, {"content": "started"}, finished, {"content": "done"}, remote("list_async_tasks")]),
    "a subagent has no task tools": ({}, [DELEGATE, START, {"content": "seen"}]),
    "an answer that is not text": ({}, [START, answered_with(5), {"content": "found it"}]),
    "tasks under a profile": (NEMOTRON, [START, finished, {"content": "found it"}]),
}


def check_async_cases(names: list[str]) -> int:
    agents = agent_server.Server()
    bad = 0
    for name in names:
        env, replies = ASYNC_CASES[name]
        seen = []
        with tempfile.NamedTemporaryFile("w", suffix=".json") as config:
            json.dump([{**spec, "url": agents.url} for spec in REMOTE], config)
            config.flush()
            for side in (python, blood):
                agents.reset()
                result = observe(side, {**env, "ASYNC_SUBAGENTS_FILE": config.name}, replies, agents)
                result["server"] = [(method, path, unrooted(body), headers["x-team"]) for method, path, body, headers in agents.log]
                seen.append(json.loads(MESSAGE_ID.sub("ID", json.dumps(result, default=repr))))
        want, got = seen
        where = report.divergence(want["requests"], got["requests"])
        for key in ("answer", "server"):
            if want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        if where:
            bad += 1
            print(f"FAIL {name} (async subagents): {where}")
    agents.http.shutdown()
    print(f"run with async subagents: {len(names) - bad} of {len(names)} conversations are the same")
    return bad


def python_processes(root: Path, url: str, env: dict) -> list[str | None]:
    """Upstream's side of a saved thread that several processes take up: a new agent for each, over one saver."""
    saver, specs, answers = InMemorySaver(), json.loads(Path(env["ASYNC_SUBAGENTS_FILE"]).read_text()), []
    for offered, prompt in json.loads(env["STEPS"]):
        agent = create_deep_agent(model=chat_model(env, url), backend=FilesystemBackend(root_dir=root, virtual_mode=True),
                                  subagents=specs if offered else None, checkpointer=saver)
        state = agent.invoke({"messages": [{"role": "user", "content": prompt}]}, {"configurable": {"thread_id": env["THREAD_ID"]}})
        answers.append(state["messages"][-1].text)
    return answers


def blood_processes(root: Path, url: str, env: dict) -> list[str | None]:
    answers = []
    with tempfile.TemporaryDirectory() as kept:
        for offered, prompt in json.loads(env["STEPS"]):
            settings = {**os.environ, **env, "ROOT": str(root), "URL": f"{url}/chat/completions", "THREAD": "1", "CHECKPOINTS": f"{kept}/threads.db"}
            if not offered:
                del settings["ASYNC_SUBAGENTS_FILE"]
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=settings, input=json.dumps({"say": prompt}) + "\n",
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done
            answers.append(json.loads(done.stdout)["answer"])
    return answers


"""Saved threads with tasks: whether each process is given the specs, its prompt, and the replies."""
ASYNC_THREAD_CASES: dict[str, tuple[list, list]] = {
    "tasks outlive a process without the specs": (
        [(True, "go"), (False, "b"), (True, "list")],
        [START, {"content": "started"}, {"content": "b"}, remote("list_async_tasks"), {"content": "done"}]),
    "the server is told the saved thread": (
        [(True, "go"), (True, "more")],
        [START, {"content": "started"}, remote("update_async_task", **ON_TASK, message="and more"), {"content": "done"}]),
}


def check_async_thread_cases(names: list[str]) -> int:
    agents = agent_server.Server()
    bad = 0
    for name in names:
        steps, replies = ASYNC_THREAD_CASES[name]
        seen = []
        with tempfile.NamedTemporaryFile("w", suffix=".json") as config:
            json.dump([{**spec, "url": agents.url} for spec in REMOTE], config)
            config.flush()
            env = {"ASYNC_SUBAGENTS_FILE": config.name, "THREAD_ID": "conv-7", "STEPS": json.dumps(steps)}
            for side in (python_processes, blood_processes):
                agents.reset()
                result = observe(side, env, replies, agents)
                result["server"] = [(method, path, body) for method, path, body, _ in agents.log]
                seen.append(json.loads(MESSAGE_ID.sub("ID", json.dumps(result, default=repr))))
        want, got = seen
        where = report.divergence(want["requests"], got["requests"])
        for key in ("answer", "server"):
            if want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        told = json.dumps(got["server"])
        if '"parent_thread_id": "conv-7"' not in told:
            where = where or "the server was not told the thread"
        if where:
            bad += 1
            print(f"FAIL {name} (async subagents, saved thread): {where}")
    agents.http.shutdown()
    print(f"run with saved async tasks: {len(names) - bad} of {len(names)} conversations are the same")
    return bad


def unrooted(body: object) -> object:
    """Upstream names the caller's thread in a task's metadata. These cases save no thread, so the program names none."""
    if isinstance(body, dict):
        kept = {key: unrooted(value) for key, value in body.items() if key not in ("parent_thread_id", "parent_assistant_id", "deepagents_parent")}
        return {key: value for key, value in kept.items() if (key, value) != ("config", {"configurable": {}})}
    return [unrooted(value) for value in body] if isinstance(body, list) else body


def main() -> int:
    """`--shard I/N` runs every Nth check and conversation, starting at the Ith, so that N processes cover them all."""
    index, shards = map(int, sys.argv[sys.argv.index("--shard") + 1].split("/")) if "--shard" in sys.argv else (1, 1)
    units = [
        *(("check", check) for check in (check_interrupt, check_steps, check_key_and_tls, check_windows, check_mcp_servers, check_mcp_signals,
                                          check_two_questions, check_thread_settings, check_checkpoint_files, check_command_signals, check_ignored_signals, check_late_answer)),
        *(("mcp", name) for name in MCP_CASES),
        *(("thread", name) for name in THREAD_CASES),
        *(("async", name) for name in ASYNC_CASES),
        *(("saved", name) for name in ASYNC_THREAD_CASES),
        *(("case", (name, stream)) for name in CASES for stream in ({}, {"STREAM": "1"})),
    ]
    mine = {kind: [unit for of, unit in units[index - 1::shards] if of == kind] for kind in ("check", "mcp", "thread", "async", "saved", "case")}
    for check in mine["check"]:
        check()
    bad = check_mcp_cases(mine["mcp"]) + check_thread_cases(mine["thread"]) + check_async_cases(mine["async"]) + check_async_thread_cases(mine["saved"])
    different = bad
    for name, stream in mine["case"]:
        env, replies = CASES[name]
        want, got = (observe(side, {**env, **stream}, replies) for side in (python, blood))
        where = report.divergence(want["requests"], got["requests"])
        for key in ("answer", "files"):
            if want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        if where:
            bad += 1
            print(f"FAIL {name}{' (stream)' if stream else ''}: {where}")
    print(f"run: {len(mine['case']) - bad + different} of {len(mine['case'])} conversations are the same")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
