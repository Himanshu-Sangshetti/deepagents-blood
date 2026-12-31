"""Applications a company could have written on deepagents, on its documented API alone. Nothing here knows which package runs.

`APPS` has one builder for each. It takes the model, the checkpointer and a folder of the application's own, and returns the
agent.
"""

import operator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallLimitMiddleware, dynamic_prompt
from langchain.agents.structured_output import ToolStrategy
from langchain.tools import InjectedState, ToolRuntime, tool
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from deepagents import CompiledSubAgent, FilesystemPermission, SubAgent, create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, LocalShellBackend, StateBackend, StoreBackend

# A support desk: tools that read and write state, hooks that count, and refunds a person has to approve.


class DeskState(AgentState):
    ticket: NotRequired[str]
    spent: Annotated[int, operator.add]


class Ledger(AgentMiddleware):
    """Counts model calls and tool calls, and writes the count where a report would read it."""

    state_schema = DeskState

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[str] = []

    def before_agent(self, state: DeskState, runtime: Any) -> dict[str, Any] | None:
        self.seen.append(f"start with {len(state['messages'])} messages")
        return {"spent": 0}

    def after_model(self, state: DeskState, runtime: Any) -> dict[str, Any] | None:
        last = state["messages"][-1]
        return {"spent": 1} if isinstance(last, AIMessage) and last.tool_calls else None

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        self.seen.append(f"model sees {[t.name for t in request.tools][-3:]}")
        return handler(request.override(model_settings={**request.model_settings, "temperature": 0.25}))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        self.seen.append(f"model sees {[t.name for t in request.tools][-3:]}")
        return await handler(request.override(model_settings={**request.model_settings, "temperature": 0.25}))

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        self.seen.append(f"tool {request.tool_call['name']}")
        result = handler(request)
        if isinstance(result, ToolMessage) and request.tool_call["name"] == "find_order":
            return result.model_copy(update={"content": f"{result.content} (checked)"})
        return result

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        self.seen.append(f"tool {request.tool_call['name']}")
        result = await handler(request)
        if isinstance(result, ToolMessage) and request.tool_call["name"] == "find_order":
            return result.model_copy(update={"content": f"{result.content} (checked)"})
        return result


@tool
def find_order(order: str, state: Annotated[dict, InjectedState]) -> str:
    """Find an order by its number."""
    return f"order {order}: 40 EUR, ticket {state.get('ticket', 'none')}, {len(state['messages'])} messages so far"


@tool
def open_ticket(title: str, runtime: ToolRuntime) -> Command:
    """Open a ticket."""
    done = ToolMessage(f"opened {title}", tool_call_id=runtime.tool_call_id)
    return Command(update={"ticket": title, "messages": [done]})


@tool
def refund(order: str, amount: int) -> str:
    """Pay money back."""
    if amount < 0:
        raise ValueError("a refund cannot be negative")
    return f"refunded {amount} EUR for {order}"


def support_desk(model: Any, saver: Any, folder: Path) -> Any:
    return create_deep_agent(
        model=model,
        tools=[find_order, open_ticket, refund],
        system_prompt="You answer customers.",
        middleware=[Ledger()],
        interrupt_on={"refund": {"allowed_decisions": ["approve", "edit", "reject"], "description": "Money leaves the company"}},
        checkpointer=saver,
        name="desk",
    )


# A research team: subagents of all three kinds, run side by side, and one that answers with a structure.


class Finding(BaseModel):
    """What a specialist found."""

    claim: str
    confidence: float = Field(ge=0, le=1)


@tool
async def search(query: str) -> str:
    """Search the library."""
    return f"3 papers about {query}"


@tool
def confirm(claim: str) -> str:
    """Ask the editor whether a claim may be printed."""
    first = interrupt({"question": "May this be printed?", "claim": claim})
    second = interrupt({"question": "Under which name?", "after": first})
    return f"{claim}: {first}, signed {second}"


def research_team(model: Any, saver: Any, folder: Path) -> Any:
    analyst: SubAgent = {
        "name": "analyst",
        "description": "Weighs evidence",
        "system_prompt": "You weigh evidence.",
        "tools": [search],
        "response_format": ToolStrategy(Finding),
    }
    judge: SubAgent = {
        "name": "judge",
        "description": "Has the last word",
        "system_prompt": "You judge.",
        "tools": [search],
        "response_format": Finding,
    }
    editor: SubAgent = {"name": "editor", "description": "Asks before printing", "system_prompt": "You edit.", "tools": [confirm]}
    clerk: CompiledSubAgent = {
        "name": "clerk",
        "description": "Files papers",
        "runnable": create_agent(model, tools=[search], system_prompt="You file papers.", name="clerk"),
    }
    return create_deep_agent(model=model, tools=[confirm], subagents=[analyst, judge, editor, clerk], checkpointer=saver)


# A report writer: an answer with a schema, a context, a prompt made for each user, and notes that outlive the thread.


@dataclass
class Reader:
    name: str
    language: str = "English"


class Report(BaseModel):
    """The finished report."""

    title: str
    pages: int = Field(description="How long it is", gt=0)
    tags: list[str] = []


@dynamic_prompt
def in_their_language(request: Any) -> str:
    return f"{request.system_prompt or ''}\nWrite in {request.runtime.context.language} for {request.runtime.context.name}."


@tool
def progress(done: int, runtime: ToolRuntime[Reader]) -> str:
    """Say how far the report is."""
    get_stream_writer()({"done": done, "for": runtime.context.name})
    return f"{done}% done"


def report_writer(model: Any, saver: Any, folder: Path) -> Any:
    return create_deep_agent(
        model=model,
        tools=[progress],
        middleware=[in_their_language, ToolCallLimitMiddleware(thread_limit=20)],
        response_format=ToolStrategy(Report),
        context_schema=Reader,
        backend=CompositeBackend(StateBackend(), {"/memories/": StoreBackend(namespace=lambda _runtime: ("notes",))}),
        store=InMemoryStore(),
        checkpointer=saver,
    )


# A coding agent on a real folder: files, a shell, memory, skills, and a place it may not read.


def coder(model: Any, saver: Any, folder: Path) -> Any:
    (folder / "skills/release").mkdir(parents=True, exist_ok=True)
    (folder / "skills/release/SKILL.md").write_text("---\nname: release\ndescription: How to release\n---\nTag it.\n")
    (folder / "AGENTS.md").write_text("Prefer short names.\n")
    if not (folder / "app.py").exists():
        (folder / "app.py").write_text("def main():\n    return 1\n")
    return create_deep_agent(
        model=model,
        backend=LocalShellBackend(root_dir=folder, virtual_mode=True, env={"PATH": "/usr/bin:/bin"}),
        memory=["/AGENTS.md"],
        skills=["/skills/"],
        checkpointer=saver,
    )


def archive(model: Any, saver: Any, folder: Path) -> Any:
    (folder / "secret").mkdir(parents=True, exist_ok=True)
    (folder / "secret/key.txt").write_text("hush\n")
    (folder / "open.txt").write_text("hello\n")
    return create_deep_agent(
        model=model,
        backend=FilesystemBackend(root_dir=folder, virtual_mode=True),
        permissions=[FilesystemPermission(operations=["read", "write"], paths=["/secret/**"], mode="deny")],
        checkpointer=saver,
        interrupt_on={"write_file": True},
    )


APPS = {"desk": support_desk, "team": research_team, "report": report_writer, "coder": coder, "archive": archive}
