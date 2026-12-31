"""long_agent.py TURNS [saver] [values]: one agent run of TURNS tool turns through the SDK, with a scripted model in this process.

With `saver` the run keeps its thread in LangGraph's `InMemorySaver`, and with `values` it is read as
`stream(stream_mode="values")` in place of `invoke`. PYTHONPATH picks the SDK: upstream's package, or the Blood shim. Prints the wall time and this process's CPU time of
`invoke` or of the whole stream, and the peak RSS. Linux only.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

TURNS = int(sys.argv[1])


class Scripted(BaseChatModel):
    turn: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        done = self.turn
        self.turn += 1
        if done == TURNS:
            message = AIMessage("finished", id="last")
        else:
            call = {"name": "lookup", "args": {"key": f"item {done}"}, "id": f"call_{done}"}
            message = AIMessage(f"Looking up item {done}.", id=f"ai_{done}", tool_calls=[call])
        return ChatResult(generations=[ChatGeneration(message=message)])


@tool
def lookup(key: str) -> str:
    """Look a key up."""
    return f"{key}: " + "value " * 30


def peak_mb() -> float:
    """The peak RSS of this process and of the Blood processes it still keeps, added up."""
    children = [pid for task in Path("/proc/self/task").iterdir() for pid in (task / "children").read_text().split()]
    peaks = [line for pid in ("self", *children) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if line.startswith("VmHWM")]
    return sum(int(line.split()[1]) for line in peaks) / 1024


options = {}
config = None
streamed = "values" in sys.argv[2:]
if "saver" in sys.argv[2:]:
    from langgraph.checkpoint.memory import InMemorySaver

    options["checkpointer"] = InMemorySaver()
    config = {"configurable": {"thread_id": "1"}}
agent = create_deep_agent(model=Scripted(), tools=[lookup], **options)
cpu = time.process_time()
started = time.perf_counter()
given = {"messages": [{"role": "user", "content": "do the task"}]}
if streamed:
    for state in agent.stream(given, config, stream_mode="values"):
        pass
    messages = state["messages"]
else:
    messages = agent.invoke(given, config)["messages"]
wall = time.perf_counter() - started
if len(messages) != 2 * TURNS + 2:
    sys.exit(f"{len(messages)} messages after {TURNS} turns")
print(json.dumps({"wall_ms": wall * 1000, "cpu_ms": (time.process_time() - cpu) * 1000, "rss_mb": peak_mb()}))
