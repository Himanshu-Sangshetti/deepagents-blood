"""The upstream side of the end-to-end tasks: one agent process, built with deepagents' public API.

argv[1] is a JSON file of settings. Each stdin line is one step; each step answers with one JSON line on stdout:

    {"say": TEXT}          a user message
    {"decide": {ID: ...}}  approve or reject the pending tool calls, by their file path
    {"continue": true}     carry on from the last checkpoint
    {"resume": VALUE}      answer the questions, whatever they are
    {"resume_by_file": {PATH: ...}} answer each open question by its id, with the decision for the file it is about
"""

import asyncio
import json
import sys
import warnings

warnings.filterwarnings("ignore")

from deepagents import create_deep_agent  # noqa: E402
from deepagents.backends import FilesystemBackend, LocalShellBackend  # noqa: E402
from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402
from langgraph.types import Command  # noqa: E402
from langchain.agents.middleware import TodoListMiddleware  # noqa: E402


async def serve(agent, config: dict, **options: str) -> None:
    pending: list[dict] = []
    interrupts: list = []
    loop = asyncio.get_running_loop()
    while line := await loop.run_in_executor(None, sys.stdin.readline):
        step = json.loads(line)
        if "say" in step:
            request = {"messages": [{"role": "user", "content": step["say"]}]}
        elif "decide" in step:
            kinds = [step["decide"].get(call["args"].get("file_path"), "reject") for call in pending]
            request = Command(resume={"decisions": [{"type": kind} for kind in kinds]})
        elif "resume" in step:
            request = Command(resume=step["resume"])
        elif "resume_by_file" in step:
            request = Command(resume={question.id: {"decisions": [step["resume_by_file"][question.value["action_requests"][0]["args"]["file_path"]]]} for question in interrupts})
        else:
            request = None
        state = await agent.ainvoke(request, config=config, **options)
        interrupts = state.get("__interrupt__") or []
        pending = [call for interrupt in interrupts for call in interrupt.value["action_requests"]]
        answer = None if pending else state["messages"][-1].text
        print(json.dumps({"answer": answer, "pending": pending, "questions": [question.value for question in interrupts]}), flush=True)


async def announce(agent, config: dict, **options: str) -> None:
    print("READY", flush=True)
    await serve(agent, config, **options)


async def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as handle:
        settings = json.load(handle)
    if settings["model"].startswith("anthropic:"):
        name = settings["model"].removeprefix("anthropic:")
        model = ChatAnthropic(model=name, base_url=settings["url"].removesuffix("/v1"), api_key="unused", max_retries=0)
    else:
        model = ChatOpenAI(model=settings["model"], base_url=settings["url"], api_key="unused", max_retries=0)
    if window := settings.get("context_window"):
        model.profile = {**(model.profile or {}), "max_input_tokens": window}
    if settings.get("shell"):
        backend = LocalShellBackend(root_dir=settings["root"], virtual_mode=True, inherit_env=True)
    else:
        backend = FilesystemBackend(root_dir=settings["root"], virtual_mode=True)
    options = {key: settings[key] for key in ("skills", "memory", "interrupt_on") if key in settings}
    if settings.get("todos"):
        options["middleware"] = [TodoListMiddleware()]
    config = {"configurable": {"thread_id": settings.get("thread_id", "e2e")}, "recursion_limit": 200}

    if "mcp" in settings:
        from langchain.mcp import MCPAdapter

        async with MCPAdapter({"mcpServers": settings["mcp"]}) as adapter:
            tools = await adapter.list_tools()
            await announce(create_deep_agent(model=model, backend=backend, tools=tools, **options), config)
    elif "checkpoints" in settings:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(settings["checkpoints"]) as saver:
            agent = create_deep_agent(model=model, backend=backend, checkpointer=saver, **options)
            # The default writes checkpoints in the background, so a kill may or may not lose the last one.
            await announce(agent, config, durability="sync")
    else:
        from langgraph.checkpoint.memory import InMemorySaver

        saver = InMemorySaver() if settings.get("threads") else None
        await announce(create_deep_agent(model=model, backend=backend, checkpointer=saver, **options), config)


asyncio.run(main())
