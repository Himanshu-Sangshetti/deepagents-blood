"""An agent built from a description that is plain data, so that both packages can be handed the same random one."""

import operator
from pathlib import Path
from typing import Annotated, Any, NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, ModelCallLimitMiddleware, ToolCallLimitMiddleware, hook_config
from langchain.agents.structured_output import ToolStrategy
from langchain.tools import InjectedState, ToolRuntime, tool
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.tools import ToolException
from langgraph.config import get_stream_writer
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, LocalShellBackend, StateBackend, StoreBackend


class Answer(BaseModel):
    """The final answer."""

    title: str
    count: int = Field(ge=0)


@tool
def lookup(key: str, state: Annotated[dict, InjectedState]) -> str:
    """Look a key up."""
    return f"{key}: {len(state['messages'])} messages, note {state.get('note', 'none')}"


@tool
def big(size: int) -> str:
    """Return a lot of text."""
    return "".join(f"line {i} of the big answer\n" for i in range(size))


@tool
def table(rows: int = 2) -> list:
    """Return rows."""
    return [{"row": i} for i in range(rows)]


@tool
def blocks(text: str) -> list:
    """Return content blocks."""
    return [{"type": "text", "text": text}, {"type": "text", "text": text.upper()}]


@tool(response_format="content_and_artifact")
def receipt(item: str) -> tuple[str, dict]:
    """Make a receipt."""
    return f"receipt for {item}", {"item": item, "lines": [1, 2]}


@tool
def fragile(value: int) -> str:
    """Fail on a negative value."""
    if value < 0:
        raise ToolException(f"{value} is negative")
    return str(value)


fragile.handle_tool_error = True


@tool
def explode(value: int) -> str:
    """Raise on an odd value."""
    if value % 2:
        raise RuntimeError(f"{value} is odd")
    return str(value)


@tool(return_direct=True)
def finish(text: str) -> str:
    """Answer the user directly."""
    return f"final: {text}"


@tool
async def slow(query: str) -> str:
    """An asynchronous search."""
    return f"found {query}"


@tool
def note(text: str, runtime: ToolRuntime) -> Command:
    """Keep a note."""
    done = ToolMessage(f"noted {text}", tool_call_id=runtime.tool_call_id)
    return Command(update={"note": text, "tally": 1, "messages": [done]})


@tool
def ask(question: str) -> str:
    """Ask the user."""
    return f"{question} -> {interrupt({'question': question})}"


@tool
def report(step: int) -> str:
    """Report progress."""
    get_stream_writer()({"step": step})
    return "reported"


TOOLS = {t.name: t for t in (lookup, big, table, blocks, receipt, fragile, explode, finish, slow, note, ask, report)}


class Notes(AgentState):
    note: NotRequired[str]
    tally: Annotated[int, operator.add]
    seen: Annotated[list, operator.add]


class Recorder(AgentMiddleware):
    state_schema = Notes

    def before_agent(self, state: Any, runtime: Any) -> Any:
        return {"seen": [f"start {len(state['messages'])}"], "tally": 0}

    def before_model(self, state: Any, runtime: Any) -> Any:
        return {"seen": [f"model {len(state['messages'])}"]}

    def after_model(self, state: Any, runtime: Any) -> Any:
        asked = next(m for m in reversed(state["messages"]) if isinstance(m, AIMessage))
        return {"seen": [f"calls {[c['name'] for c in asked.tool_calls]}"]}

    def after_agent(self, state: Any, runtime: Any) -> Any:
        return {"seen": ["end"]}


class Stamp(AgentMiddleware):
    """Rewrites the request and the results."""

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        prompt = f"{request.system_message.text if request.system_message else ''}\nStamped."
        return handler(request.override(system_message=SystemMessage(prompt), model_settings={"temperature": 0.5}))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        prompt = f"{request.system_message.text if request.system_message else ''}\nStamped."
        return await handler(request.override(system_message=SystemMessage(prompt), model_settings={"temperature": 0.5}))

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self.stamp(handler(request))

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self.stamp(await handler(request))

    @staticmethod
    def stamp(result: Any) -> Any:
        if isinstance(result, ToolMessage) and isinstance(result.content, str):
            return result.model_copy(update={"content": f"{result.content} [stamped]"})
        return result


class Bouncer(AgentMiddleware):
    """Ends the run before the model when the conversation is long."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    @hook_config(can_jump_to=["end"])
    def before_model(self, state: Any, runtime: Any) -> Any:
        if len(state["messages"]) > self.limit:
            return {"jump_to": "end", "messages": [AIMessage("too long", id=f"bounce-{len(state['messages'])}")]}
        return None


def middleware(spec: list[list[Any]]) -> list[Any]:
    made = {
        "recorder": lambda _: Recorder(),
        "stamp": lambda _: Stamp(),
        "bouncer": Bouncer,
        "tool_limit": lambda n: ToolCallLimitMiddleware(run_limit=n),
        "model_limit": lambda n: ModelCallLimitMiddleware(run_limit=n, exit_behavior="end"),
    }
    return [made[name](arg) for name, arg in spec]


def answer_format(kind: str | None) -> Any:
    if kind is None:
        return None
    if kind == "tool":
        return ToolStrategy(Answer)
    if kind == "schema":
        return ToolStrategy({"title": "Answer", "description": "The answer.", "type": "object", "properties": {"title": {"type": "string"}, "count": {"type": "integer"}}, "required": ["title"]})
    return Answer


def build(spec: dict[str, Any], model: Any, saver: Any, folder: Path) -> Any:
    for name, text in spec["disk"].items():
        path = folder / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    options: dict[str, Any] = {"model": model, "checkpointer": saver}
    if spec["backend"] == "fs":
        options["backend"] = FilesystemBackend(root_dir=folder, virtual_mode=True)
    elif spec["backend"] == "shell":
        options["backend"] = LocalShellBackend(root_dir=folder, virtual_mode=True, env={"PATH": "/usr/bin:/bin"})
    elif spec["backend"] == "composite":
        options["backend"] = CompositeBackend(StateBackend(), {"/memories/": StoreBackend(namespace=lambda _: ("notes",))})
        options["store"] = InMemoryStore()
    for key in ("system_prompt", "memory", "skills", "name"):
        if spec.get(key) is not None:
            options[key] = spec[key]
    if isinstance(spec.get("system_prompt"), list):
        options["system_prompt"] = SystemMessage(content=spec["system_prompt"])
    options["tools"] = [TOOLS[n] for n in spec["tools"]]
    options["middleware"] = middleware(spec["middleware"])
    if spec["permissions"]:
        options["permissions"] = [FilesystemPermission(**rule) for rule in spec["permissions"]]
    if spec["interrupt_on"]:
        options["interrupt_on"] = spec["interrupt_on"]
    if spec["response_format"]:
        options["response_format"] = answer_format(spec["response_format"])
    subagents = []
    for sub in spec["subagents"]:
        if sub["compiled"]:
            runnable = create_agent(model, tools=[TOOLS[n] for n in sub["tools"]], system_prompt="Compiled.", name=sub["name"])
            subagents.append({"name": sub["name"], "description": "Compiled helper", "runnable": runnable})
            continue
        made = {"name": sub["name"], "description": f"Helper {sub['name']}", "system_prompt": f"You are {sub['name']}."}
        made["tools"] = [TOOLS[n] for n in sub["tools"]]
        made["middleware"] = middleware(sub["middleware"])
        if sub["response_format"]:
            made["response_format"] = answer_format(sub["response_format"])
        if sub["interrupt_on"]:
            made["interrupt_on"] = sub["interrupt_on"]
        subagents.append(made)
    if subagents:
        options["subagents"] = subagents
    return create_deep_agent(**options)
