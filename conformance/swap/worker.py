"""One process of an application: it takes turns as JSON lines on stdin and answers with what a caller could observe.

    worker.py SIDE_PATH      the folder `import deepagents` finds the package in

A turn is `{"app", "thread", "do", ...}`: see `Program`. The parent decides which package runs which turn of a thread, so a
thread can move between them.
"""

import asyncio
import contextlib
import functools
import itertools
import json
import os
import re
import sqlite3
import sys
import warnings
from pathlib import Path
from typing import Any

sys.path.insert(0, sys.argv[1])
sys.path.append(str(Path(__file__).parents[2] / ".upstream/swap-deps"))
warnings.simplefilter("ignore")
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "false")

import apps
import fuzz_apps
from langchain_core.messages import BaseMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command, Interrupt
from pydantic import BaseModel
from savers import CountingSaver

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b[0-9a-f]{32}\b")


def plain(value: Any) -> Any:
    """`value` as JSON, with the classes that a caller could tell apart."""
    if isinstance(value, BaseMessage):
        fields = {k: plain(v) for k, v in value.model_dump().items() if v not in (None, [], {}, "", False)}
        return {type(value).__name__: fields}
    if isinstance(value, Interrupt):
        return {"Interrupt": plain(value.value), "id": value.id}
    if isinstance(value, BaseModel):
        return {type(value).__name__: plain(value.model_dump())}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if value and all(isinstance(v, Interrupt) for v in value):
            # Questions asked side by side come in the order they were asked, which is a race.
            value = sorted(value, key=lambda i: str(i.value))
        return [plain(v) for v in value]
    return value if value is None or isinstance(value, (str, int, float, bool)) else repr(value)


def steady(value: Any, folder: Path) -> Any:
    """The same with the folder and every random id replaced by a fixed name; which ids are equal still shows."""
    names: dict[str, str] = {}
    text = json.dumps(value, ensure_ascii=False).replace(str(folder), "FOLDER")
    text = UUID.sub(lambda m: names.setdefault(m[0], f"<id {len(names) + 1}>"), text)
    return json.loads(re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+(\+00:00|Z)", "<time>", text))


class Program:
    def __init__(self) -> None:
        self.savers: dict[str, Any] = {}
        # One loop for all turns, as a server has: the model's client keeps its connections in it.
        self.loop = asyncio.Runner()
        self.agents: dict[tuple[str, str, str], Any] = {}
        # One model for all agents. The client of a dropped one closes itself in the loop once it is collected, when its
        # socket is closed already, and so stops the loop from watching the new connection that has the same descriptor.
        self.models: dict[str, ChatOpenAI] = {}

    def saver(self, kind: str) -> Any:
        if kind not in self.savers:
            scheme, _, where = kind.partition(":")
            if scheme == "sqlite":
                made = SqliteSaver(sqlite3.connect(where, check_same_thread=False))
                made.setup()
            elif scheme == "postgres":
                from langgraph.checkpoint.postgres import PostgresSaver
                from psycopg import Connection
                from psycopg.rows import dict_row

                made = PostgresSaver(Connection.connect(where, autocommit=True, prepare_threshold=0, row_factory=dict_row))
                made.setup()
            else:
                made = {"memory": InMemorySaver, "counting": lambda: CountingSaver(where)}[scheme]()
            self.savers[kind] = made
        return self.savers[kind]

    def agent(self, turn: dict[str, Any], saver: Any = None) -> Any:
        """The application, built once for each checkpointer as a server would. An event loop's own checkpointer needs its own."""
        key = (turn["app"], turn["saver"], turn["folder"])
        if saver is not None or key not in self.agents:
            url = turn["url"]
            if url not in self.models:
                self.models[url] = ChatOpenAI(model="gpt-4.1-mini", base_url=url, api_key="not-a-key", max_retries=0, use_responses_api=False)
            build = functools.partial(fuzz_apps.build, turn["spec"]) if "spec" in turn else apps.APPS[turn["app"]]
            built = build(self.models[url], saver or self.saver(turn["saver"]), Path(turn["folder"]))
            if saver is not None:
                return built
            self.agents[key] = built
        return self.agents[key]

    @contextlib.asynccontextmanager
    async def async_agent(self, turn: dict[str, Any]) -> Any:
        """The same on the asynchronous checkpointer for the same database."""
        scheme, _, where = turn["saver"].partition(":")
        if scheme == "sqlite":
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

            async with AsyncSqliteSaver.from_conn_string(where) as saver:
                yield self.agent(turn, saver)
        elif scheme == "postgres":
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            async with AsyncPostgresSaver.from_conn_string(where) as saver:
                yield self.agent(turn, saver)
        else:
            yield self.agent(turn)

    def take(self, turn: dict[str, Any]) -> Any:
        """`do` is a method of the agent. `say`, `resume` or neither is its input; `with` holds its other arguments."""
        config = {"configurable": {"thread_id": turn["thread"]}, **turn.get("config", {})}
        agent = self.agent(turn)
        if "back" in turn:
            config = list(agent.get_state_history(config))[turn["back"]].config
        do, options = turn["do"], dict(turn.get("with", {}))
        if "context" in options:
            options["context"] = apps.Reader(**options["context"])
        if do == "get_state":
            return self.state(agent.get_state(config))
        if do == "history":
            return [self.state(s) for s in agent.get_state_history(config)]
        if do == "update_state":
            agent.update_state(config, turn["values"], **options)
            return self.state(agent.get_state(config))
        given: Any = None
        if "say" in turn:
            given = {"messages": [{"role": "user", "content": turn["say"]}]}
        elif "resume" in turn:
            given = Command(resume=turn["resume"])
        elif "answers" in turn:
            open_ones = sorted(agent.get_state(config).interrupts, key=lambda i: str(i.value))
            given = Command(resume={i.id: a for i, a in zip(open_ones, turn["answers"], strict=True)})
        elif "decide" in turn:
            given = self.decide(agent.get_state(config).interrupts, turn["decide"])
        if do == "invoke":
            return agent.invoke(given, config, **options)
        if do == "stream":
            with contextlib.closing(agent.stream(given, config, **options)) as parts:
                return list(itertools.islice(parts, turn.get("leave")))
        return self.loop.run(self.atake(turn, given, config, options))

    @staticmethod
    def decide(interrupts: Any, kinds: list[str]) -> Any:
        """A resume that answers whatever is open: each action of an approval, or a plain question."""
        answers = {}
        for one in sorted(interrupts, key=lambda i: str(i.value)):
            if not (isinstance(one.value, dict) and "action_requests" in one.value):
                answers[one.id] = f"answer {kinds[0]}"
                continue
            decisions = []
            for n, action in enumerate(one.value["action_requests"]):
                kind = kinds[n % len(kinds)]
                more = {"edit": {"edited_action": {"name": action["name"], "args": action["args"]}}, "reject": {"message": "no"}, "respond": {"message": "instead"}}
                decisions.append({"type": kind, **more.get(kind, {})})
            answers[one.id] = {"decisions": decisions}
        if len(answers) == 1:
            return Command(resume=next(iter(answers.values())))
        return Command(resume=answers or "nothing open")

    async def atake(self, turn: dict[str, Any], given: Any, config: dict[str, Any], options: dict[str, Any]) -> Any:
        async with self.async_agent(turn) as agent:
            if turn["do"] == "ainvoke":
                return await agent.ainvoke(given, config, **options)
            if turn["do"] == "aget_state":
                return self.state(await agent.aget_state(config))
            if turn["do"] == "ahistory":
                return [self.state(s) async for s in agent.aget_state_history(config)]
            assert turn["do"] == "astream"
            out = []
            async with contextlib.aclosing(agent.astream(given, config, **options)) as parts:
                async for part in parts:
                    out.append(part)
                    if len(out) == turn.get("leave"):
                        break
            return out

    @staticmethod
    def state(snapshot: Any) -> dict[str, Any]:
        return {
            "values": snapshot.values,
            "next": snapshot.next,
            "step": snapshot.metadata and (snapshot.metadata["source"], snapshot.metadata["step"]),
            "tasks": [(t.name, t.interrupts, t.error and str(t.error)) for t in snapshot.tasks],
            "interrupts": snapshot.interrupts,
        }


def main() -> None:
    program = Program()
    for line in sys.stdin:
        turn = json.loads(line)
        try:
            answer = {"gave": plain(program.take(turn))}
        except Exception as error:  # noqa: BLE001  # What it raises is part of what is compared.
            answer = {"raised": [c.__name__ for c in type(error).__mro__[:-2]], "text": str(error)}
        print(json.dumps(steady(answer, Path(turn["folder"]))), flush=True)


if __name__ == "__main__":
    main()
