# Swapping Python deepagents for Blood and back

A drop-in is the `deepagents` package installed from Blood's wheel in place of PyPI's `deepagents` `0.7.58`. Same import
name, same modules, same dependencies. Applications written against upstream's documented API run unchanged, and a thread
they wrote under one package goes on under the other and back.

That is checked, not assumed:

- `conformance/check_swap.py` (gate step `check_swap`, about 40 s). `conformance/swap/apps.py` holds five applications
  written only against upstream's public API: a support desk with custom tools, state schema, a middleware and
  `interrupt_on`; a research team with subagents of all three kinds, structured answers and two tools that `interrupt`;
  a report writer with `response_format=ToolStrategy`, `context_schema`, a `dynamic_prompt` and a `StoreBackend`;
  a coding agent on `LocalShellBackend` with memory and skills; and a filesystem agent with permission rules and
  `interrupt_on`. Each scenario in `SCENARIOS` is a conversation of one of them, turn by turn, with a scripted model
  (`conformance/fake_model`). Every turn runs on upstream and on Blood and everything a caller can see must be the same:
  return values, streamed chunks, raised exceptions, `get_state` and its history, the files left, and every request the
  model got. Then the same conversations move between the packages turn by turn: on an SQLite saver, a Postgres saver
  and a counting saver (integer versions), in the orders upstream-then-Blood, Blood-then-upstream, and two of each. A
  thread Blood wrote continuing on upstream and a thread upstream wrote continuing on Blood both have to give what
  upstream alone gives.
- `conformance/check_fuzz_sdk.py` (gate step `check_fuzz_sdk`, about 30 s for 60 seeds) makes random agents and
  conversations from a seed and runs each on both packages, comparing what `check_swap.py` compares. A few seeds also
  move the thread between the packages on SQLite. Streamed events of tool calls that run side by side are compared in a
  fixed order, as upstream sends them in the order they end.
- `conformance/test_checkpoints.py` runs the same checks on both packages for the checkpointer itself.
- `conformance/check_api.py` (gate step `check_api`, about 3 s) compares the public API of every module: names, `__all__`,
  callables' parameters and classes' public members, on both packages. Every difference is listed in
  `conformance/api_gaps.json`; a new gap fails the check, and so does a listed one that is gone. This document is written
  from that list and the probes behind it.

Dates and versions: upstream at commit `a0d4e8c` (v0.7.58), Blood 0.0.28, wheel `deepagents 0.7.58+blood`.

## Everything below runs the same on both

You can use, unchanged: `create_deep_agent` with every documented option (tools, middleware of your own, subagents,
`interrupt_on`, `memory`, `skills`, `permissions`, `backend`, `checkpointer`, `store`, `context_schema`,
`response_format`, `name`, `system_prompt`, `recursion_limit` at run time); the `FilesystemMiddleware`,
`SubAgentMiddleware`, `MemoryMiddleware`, `RubricMiddleware` and `AsyncSubAgentMiddleware` classes; `StateBackend`,
`FilesystemBackend`, `LocalShellBackend`, `CompositeBackend`, `StoreBackend`; `invoke`, `ainvoke`, `stream`, `astream`
with the stream modes `values`, `updates`, `messages`, `custom` and `tasks`, `subgraphs=True` and v1 and v2 output;
`batch` and `abatch`; `get_state`, `get_state_history`, `update_state` and their async forms; `interrupt_before` and
`interrupt_after`; resuming with `Command(resume=...)`, by id or plain, and answering interrupts in a tool, in a
subagent, or side by side; `get_graph().draw_mermaid()`; `agent.name`, `.checkpointer`, `.store`, `.nodes`,
`.config`, `.get_input_schema()`, `.get_input_jsonschema()`, `.get_output_jsonschema()`, `.get_name()`,
`.with_config(...)`, piping (`agent | fn`) and `isinstance(agent, Runnable)`. A deep agent used as a plain function node
of a `StateGraph` works, including interrupts inside it answered through the parent's resume and a tool's
`Command.PARENT` handoff.

Threads saved by either package are read by the other: checkpoint ids are UUIDs of version 6 (so they sort by time, as
LangGraph's do), task ids are LangGraph's xxh3 ids, channel versions are whatever the client's checkpointer counts in
(integers or text), and what is stored is LangGraph's own checkpoint shape, so `SqliteSaver` and `PostgresSaver` files
written by either package load in the other. A thread main wrote before this is continued too: a task it recorded under
Blood's older id keeps that id. The first save after a legacy UUIDv7 checkpoint writes every live channel under fresh
versions allocated by the saver. A fork counts from the newer of its own and the latest thread versions, so its writes
do not overwrite sibling checkpoints on integer-version savers. This assumes one writer per thread.

## Known ways a swap can break, worst first

### 0. A tool-call wrapper sees a `Command` where upstream gives a `ToolMessage`

With the files in the state (the default `StateBackend`), `write_file`, `edit_file` and `delete` hand
`wrap_tool_call`/`awrap_tool_call` a `Command(update={"messages": ..., "files": ...})` in Blood and a `ToolMessage`
upstream. Middleware that checks `isinstance(result, ToolMessage)`, to log, shorten or annotate a result, silently skips
these calls. Found by `check_fuzz_sdk.py`; not fixed yet.

### 1. A graph edited or driven through a LangGraph `Command`

Blood's agent is not a `CompiledStateGraph` (`isinstance(agent, CompiledStateGraph)` and `isinstance(agent, Pregel)` are
both `False`; it subclasses `Runnable` only). Code that edits a graph or drives one through LangGraph's pregel API breaks:

- `invoke`/`ainvoke`/`stream`/`astream` with a `Command` that has `goto`, `graph` or `update` raises
  `NotPortedError` (a `NotImplementedError`). Upstream runs it. Only `Command(resume=...)` is accepted as input.
- `bulk_update_state` and `abulk_update_state` do not exist (`AttributeError`).
- `update_state` and `aupdate_state` take `(config, values, as_node=None)`; upstream's `task_id` keyword is not accepted.
- `get_subgraphs` and `aget_subgraphs` do not exist (`AttributeError`).
- `get_state(config, subgraphs=True)` and `aget_state(..., subgraphs=True)` raise `TypeError`; Blood takes only `config`.
- `get_context_jsonschema`, `clear_cache`/`aclear_cache`, `copy`, `validate`, `debug`, `cache`, `cache_policy`,
  `retry_policy`, `step_timeout`, `trigger_to_nodes`, `builder` and the graph-editing methods `attach_node`,
  `attach_edge`, `attach_branch` do not exist.
- `with_config(...)` returns Blood's agent, not a `CompiledStateGraph`.

A tool or middleware hook that returns `Command(goto=...)`, `Command(resume=...)` or `Command(graph=...)` raises
`NotPortedError`; `Command(update=...)` and a tool's `Command(graph=Command.PARENT)` work. LangGraph's own `Pregel`
internals (`stream_channels_asis`, `stream_transformers`, `node_error_handler_map`, `schema_to_mapper`, `stream_eager`,
`stream_channels_list`) are not there either.

### 2. `stream_mode="tools"`, `control`, and streaming events of other versions

- `stream_mode="tools"` raises `NotPortedError`. Upstream yields per-tool-call events.
- The `control` stream option raises `NotPortedError`.
- `astream_events(version="v3")` raises `NotImplementedError` ("only supported on Runnable subclasses that implement the
  v3 streaming protocol ... Got: Agent"). Upstream returns an `AsyncGraphRunStream`.
- `get_state_history` takes `filter`, `before` and `limit` as upstream does.

### 3. Names that are still stand-ins, raising `NotPortedError` when used

They import and can be named in annotations, base classes and tuples, as upstream test files do, but using one raises
`NotPortedError`. An application is unlikely to use any of them:

- the filesystem tools' argument schemas, which code that inspects or subclasses a built-in tool's schema would name:
  `LsSchema`, `ReadFileSchema`, `WriteFileSchema`, `EditFileSchema`, `GlobSchema`, `DeleteSchema`, `ExecuteSchema`,
  `ReadVideoFileSchema`
- default tool texts, which code that extends a built-in description would read: `GREP_GLOB_DESCRIPTION`,
  `GREP_OUTPUT_MODE_DESCRIPTION`, `READ_FILE_VIDEO_TOOL_DESCRIPTION`, `ASYNC_TASK_TOOL_DESCRIPTION`
- names in private modules: `private_state_field_names`, `DEFER_LOADING` from `middleware._skill_tools`,
  `PosixProcessReader`, `WindowsProcessReader`

Two signatures differ and take every call upstream's take: `MemoryMiddleware.before_agent` and `abefore_agent` do not
require `runtime` and `config`, and `GraderResponse.model_json_schema` is declared as `(*args, **kwargs)`.

The complete list, with each place, is `conformance/api_gaps.json`.

### 4. Unknown names in submodules answer with a stand-in instead of failing

`import deepagents` itself raises `AttributeError` for a name upstream does not have. A ported submodule still answers one
with a stand-in that raises `NotPortedError` when used: `hasattr(deepagents.backends, "typo")` is `True` where upstream
says `False`. Code that detects a feature by `hasattr`/`getattr(..., None)` on a submodule will take the stand-in for the
real thing and then fail at the call, not at the probe. Importing a module that does not exist raises
`ModuleNotFoundError` as upstream does. The private modules upstream has that Blood has no file for
(`_excluded_middleware`, `middleware._overflow_clip`, `middleware._skill_tools`, `middleware._state`,
`backends._posix_process`, `backends._windows_process`) import as empty modules whose every name is such a stand-in.

### 5. `durability` is ignored

`invoke(..., durability="exit")` and `stream(..., durability=...)` are accepted and do nothing: Blood keeps a checkpoint
at every superstep, where upstream with `"exit"` keeps one when the call ends. The result of the call is the same; the
thread's `get_state_history` has more entries (11 against 2 for a short conversation), so resuming from an intermediate
checkpoint, or listing history, sees steps upstream would not have saved.

### 6. Parallel subagents' questions come in another order

When two subagents or two tool calls ask at the same time, Blood lists their questions in the order of the calls; upstream
lists them in the order they happened to ask. Answer by interrupt id (`Command(resume={id: value})`) if you depend on
which answer goes where. The swap test sorts side-by-side interrupts before comparing for this reason. Related, from
review: a plain resume with no open question does not reach the approvals of parallel subagents in Blood: each asks
again, where upstream gives the answer to the first that asks. Nothing runs unapproved.

### 7. Storage and memory differences a thread can show

- With `InMemorySaver`, `MEMORY` and `SKILLS` files read before a turn are not reloaded when they change on disk, even
  though the files were edited: Blood keeps the channels the running agent does not declare, and only `SqliteSaver`
  reloads as upstream does. (See "Threads" in `docs/COMPONENTS.md`.)
- A client's checkpointer is given the whole conversation with every change to it. Upstream's `DeltaChannel` stores only
  what was added: 129 KB against 1.6 MB after 40 tool turns. Bigger files, same values.
- Blood's built-in `deepagents run` stores its own SQLite in Blood's format, not LangGraph's, and cannot start from an
  older checkpoint. A client's own `SqliteSaver`/`PostgresSaver` is LangGraph's format and interoperates.
- `update_state` without `as_node` can pick a different next node than upstream.
- `HumanInTheLoopMiddleware` in `per_call` mode runs only as the caller's own Python object, and `interrupt_on` entries
  whose `description` or `when` is callable need Python; the wheel has a Python client, a packaged binary does not.
- A tool's `Command.PARENT` handoff leaves for the parent graph as `ParentCommand` only in the Python package; in a
  packaged Blood binary without a parent graph it fails as upstream's does.

### 8. Duck-typing misses

Some libraries ask the agent for LangGraph attributes rather than method names. Besides `isinstance` (above), the class
attributes `interrupt_before_nodes` and `interrupt_after_nodes` exist and can be assigned; `stream_channels`,
`output_channels`, `input_channels` and `channels` exist; `stream_mode`, `debug`, `retry_policy` and `step_timeout` do
not. `deepcopy(agent.with_config({}))` raises `TypeError: cannot pickle '_thread.RLock'` in Blood (upstream fails on the
same call for a different reason). Pickling the middleware and backend objects themselves works on both.

### 9. Function signatures

Blood's signatures match upstream's parameter names, order, kinds and defaults, with one exception:

- `MemoryMiddleware.before_agent(self, state, runtime, config)` and its async form: Blood gives `runtime` and `config`
  defaults. Calling it with all arguments as upstream does works; code that inspects the signature sees the difference.
- `GraderResponse.model_json_schema` is pydantic's inherited method in Blood and an override with named parameters in
  upstream. Calls work the same. It is also on `deepagents.middleware`.

These modules lack upstream's `__all__`, so `from deepagents.backends.local_shell import *` exports more than upstream:

- `deepagents.backends.local_shell`
- `deepagents.profiles.harness`
- `deepagents.profiles.provider`

`deepagents.__all__` and the other package roots match upstream, including the names added for `provider` profiles.

### 10. What the wheel and the binary are

- Linux (glibc 2.34 or newer, x86_64 and aarch64) and macOS (built on the Mac that will use it; tried on Apple Silicon).
  No Windows or musl wheel.
- The distribution version is `0.7.58+blood`. It satisfies every specifier on `0.7.58`, and PyPI refuses such a version,
  so it must come from a private index or a file. A lock file that pins the hash of PyPI's `0.7.58` will refuse it.
- Every call starts or reuses a Blood process (`deepagents/_bin/deepagents`), about 44 MB on disk and 17 MB in the
  wheel, and one process is kept per concurrent run up to a cap of 8 idle ones. A pure-Python call stack (middleware
  hooks, tools, middleware objects) runs in the Python process; the graph, model calls and checkpoint writes cross the
  pipe. Very many idle agents cost more memory than upstream's.
- Values that only Python can hold (an arbitrary object in state that is not JSON-like or a LangChain message) are
  refused where upstream's in-process checkpointer would keep them.
- `OPENAI_PROXY`, `ANTHROPIC_PROXY` and `HTTP_PROXY` are refused or ignored; there is no proxy support.
- An MCP server over `sse` or `websocket` raises `NotPortedError`. `stdio` and streamable HTTP work (see "MCP" in `docs/COMPONENTS.md`).
- A `system_prompt` template with a conversion or format spec raises `NotPortedError`.
- `RubricMiddleware` with `model` given as a name raises `NotPortedError`; a model object works.
- Model names are sent to an OpenAI-compatible server as they are; only the `anthropic:` and `nvidia:` prefixes select
  another API.

### 11. What the swap test does not compare

- The model is a scripted server (`conformance/fake_model`) reached over HTTP, as upstream's own tests do. Differences in
  a provider's wire format are covered by the model client's own tests, not by this test.
- Side-by-side interrupts are sorted before comparing, because their order is a race.
- The report writer's scenarios stay on one side ("structured report", "report stream" in `STAY`): its notes live in an
  `InMemoryStore` of the process that wrote them, which does not move between processes.
- On `InMemorySaver`, conversations run whole on each side but do not move between them (one process owns the memory);
  moving is tested on SQLite, Postgres and the counting saver.
- `astream_events` versions, `durability` values and LangGraph graph-editing calls are not in the scenarios; they are
  described above from direct probes.
- Python 3.11 and 3.12 are what the checks ran on; 3.13 is not tested.

## Checking a swap yourself

```sh
scripts/setup.sh && conformance/setup.sh
blood build
.venv/bin/python conformance/check_swap.py            # every scenario, every saver
.venv/bin/python conformance/check_swap.py --only approve --saver sqlite --verbose
.venv/bin/python conformance/check_api.py             # public API against upstream
.venv/bin/python conformance/check_api.py --write     # after a gap is closed or a new one accepted
scripts/check.sh                                      # the whole gate
```

`check_swap.py` takes `--only TEXT`, `--saver memory|sqlite|postgres|counting` and `--verbose`, and prints the whole
difference of each failing turn. `scripts/build_wheels.sh` and `blood build && scripts/build_wheel.py` make the wheel for
an actual install; `conformance/check_wheel.py` installs one in a clean environment and compares it with upstream.
