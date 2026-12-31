# Components

Every module of the upstream SDK (`libs/deepagents/deepagents`, 33,405 lines) and where it stands. For test counts, run
`conformance/run.py --summary`.

- **ported**: behaviour is complete and its upstream tests pass, apart from tests listed as out of reach
- **partial**: some of it works; the note says what
- **to do**: nothing yet

## Runtime underneath the SDK

The SDK stands on LangChain and LangGraph. Only the part it uses is rebuilt here.

| part | status | notes |
|---|---|---|
| Model and tool loop | partial | `src/langchain`: `create_agent`'s graph, its model node and tool node, with LangChain's error texts. Structured output (`structured_output.blood`): tool, provider and auto strategies, retries and routing; Python schemas are checked by the client. `src/run.blood` runs it for `deepagents run`, with no host |
| OpenAI-compatible chat model | partial | `src/model/openai.blood`, `responses.blood`, `schema.blood`: `ChatOpenAI`'s Chat Completions and Responses requests, replies, streams, usage and errors, chosen as it chooses. `deepagents run` uses it, so Codex and GPT-6 (with tools) go to `/responses`; a fake key and no TLS unless `API_KEY` and an `https://` `URL` are given |
| Anthropic chat model | partial | `src/model/anthropic.blood`: `ChatAnthropic`'s Messages request, reply, stream, usage and errors; gaps under "Chat models" |
| Model retries | ported | `src/model/retry.blood`: the SDKs' rules for what to retry and how long to wait |
| Model replay layer | ported | `src/model/replay.blood`: a JSON lines cassette, one queue per lane; it does not record |
| State, reducers, message merging | ported | `src/langchain/state.blood`, `reducers.blood`: LangGraph's channels, `add_messages` and the delta reducer; `invoke_after` takes another turn on a finished state, in memory. A fractional `recursion_limit` is ignored |
| Checkpoints and resume | partial | `src/langchain/checkpoint*.blood`: the `Checkpoints` service, with layers in memory, in an SQLite file and in the client's own checkpointer. `resume.blood` and `snapshot.blood`: going on after a crash, an answer or from an older checkpoint, `get_state`, `get_state_history`, `update_state`. Gaps under "Threads" |
| Interrupts for human approval | partial | `src/langchain/human_in_the_loop.blood`: approve, edit, reject and respond, one question per turn; `per_call` mode is not ported |
| MCP client | partial | `src/mcp`: tools over stdio and streamable HTTP as `langchain-mcp-adapters` 0.3.2 offers them, as a `Tools.Mcp` layer; `deepagents run` takes the servers in `MCP_FILE`. See "MCP" |
| Streaming of steps and tokens | partial | `src/langchain/stream.blood` makes the events of `stream` and `astream`, `stream_hub.blood` decides who sees them, `src/rpc/events.blood` carries them; `src/stream_lines.blood` prints them for `EVENTS`. `draw.blood` has the graph's nodes and edges. `conformance/check_streaming.py` compares every event with upstream. Gaps under "Streaming" |
| Middleware hooks | ported | the six hooks, `jump_to`, middleware tools and state; Blood middleware is a `Middleware` layer. A hook may return `Command`s with updates, each a write of its own, as is what it wrote through `StateBackend`; `goto`, `resume` and `graph` raise `NotPortedError`, except a tool's `Command.PARENT`, which leaves for the parent graph as `ParentCommand`. The `config` hooks and tools get lacks LangGraph's own `metadata` and `configurable` entries |
| `TodoListMiddleware` | ported | `src/middleware/todo.blood`; LangChain's, for `TODOS=1`. The shim keeps LangChain's own |
| Host callbacks over RPC | ported | `src/rpc/host.blood`, `host_layers.blood`: Python models, tools, middleware and reducers answer the runtime's services. `src/rpc/lanes.blood` gives each concurrent tool call its own lane; `conformance/shim/deepagents/_agent.py` marshals. A package over the SDK serves its own methods, with the same callbacks, lanes and events, through the `Extra` service and `serve_extra`; `conformance/rpc_extra` is one |
| Python text, time and value semantics | ported | `src/py` |

### Chat models

`src/model` holds layers of `deepagents.langchain.ChatModel`. A program wires them at `main`:

```blood
let config = deepagents.model.OpenAIConfig.from_env("gpt-4.1-mini")?       // or AnthropicConfig.from_env(model)
provide { tls.awslc.Sys } {
    provide { http.DnsLookup, tls.awslc.Live, http.Client.Reactor(http.ClientReactorConfig {}), std.tasks.PoolTasks } {
        provide {
            deepagents.langchain.ChatModel.OpenAI(config),                   // or .Anthropic(config)
            deepagents.langchain.ChatModel.Retry(deepagents.model.RetryConfig {}),
        } { ... }
    }
}
```

`ChatModel.Replay(std.sync.Shared.new_mutex(deepagents.model.Cassette.parse(text)?))` replaces the first two.
`ClientReactorConfig` needs `allow_http` and `allow_private_ips` for a local server. `src/chat_probe.blood` is a working
example, and `conformance/check_chat_models.py` runs it against `ChatOpenAI`, `ChatAnthropic` and hostile servers.

A failure's `kind` is the class LangChain raises, such as `OpenAIRateLimitError`, and `Raise.is_a` answers for its
bases, `ContextOverflowError` included. The conformance shim does not map these classes yet.

Gaps:

- DNS is not guarded: Blood 0.0.28 cannot abandon a blocked `getaddrinfo`, so a lost DNS reply can hang a request.
- No proxies: Blood 0.0.28's HTTP client has none, where upstream follows `HTTP_PROXY` and its like. `from_env` refuses `OPENAI_PROXY` and `ANTHROPIC_PROXY`; `HTTP_PROXY` is ignored.
- Redirects are followed as the SDKs do, except from https to plain http, which is refused. `[`, `]`, a backslash, a backtick and a `%` that is no escape in a `Location` are sent encoded, where httpx sends some of them as written.
- Responses: no `output_version` `v0` or `v1`, `use_previous_response_id`, computer tool outputs or custom tool input deltas. A stream that ends without `response.completed` is not refused. `LengthFinishReasonError` leaves out the usage.
- Anthropic: system messages in mid-conversation and `output_version="v1"` content are not converted, tools with a
  top-level `oneOf`, `anyOf` or `allOf` are not dropped, and a forced tool choice is kept when thinking is on.
- Anthropic: `user_profile_id` is sent in the body without its beta header. Settings the Python SDK refuses with a
  `TypeError`, such as an empty `mcp_servers` or `context_management` without `betas`, are sent and left to the API.
- A model profile only supplies Anthropic's default `max_tokens`.
- `parse_partial_json` gives up after 1000 trimmed characters, and JSON nested past 200 levels is refused.
- `NaN` and `Infinity` in a reply are refused; Python reads them.
- Token counts that do not fit in 64 bits after adding stop at the largest number; Python keeps counting.
- OpenAI: a whole reply's message is taken as the assistant's whatever its `role`; LangChain refuses one without a role.
- A streamed reply with tens of thousands of distinct tool call indexes adds up in quadratic time.
- Follow-up from review: two Responses stream items that share an `output_index` merge into one block.
- Follow-up from review: a `Location` with userinfo, a backslash, the `///host` form or an integer host is refused.

### Streaming

Gaps:

- `stream_mode="tools"` and `control` raise `NotPortedError`. No upstream test uses them.
- `astream_events` works through LangChain's own code over `astream`; `version="v3"` is not supported.
- An agent streamed inside a tool shows the last step before a breakpoint. LangGraph loses that step's events.
- The shim holds a Blood process for each run and each `task` call, so 50 subagents at once take up to 101. It keeps 8 of
  them afterwards. `deepagents run` is one process.
- Checkpoint events have no `counters_since_delta_snapshot`, and those of a subagent no `checkpoint_map` or `parents`.
- `durability` is ignored: every step is saved before the next one starts.
- A tool Blood runs itself makes no `on_tool_start` or `on_tool_end` callback.
- `get_input_jsonschema` types the keys of middleware that Blood adds as anything.
- `EVENTS=checkpoints` of `deepagents run` prints nothing without `CHECKPOINTS` or `INTERRUPT_ON`: such a run keeps none.

### MCP

`src/mcp` is what upstream gets from `MultiServerMCPClient.get_tools`: the same tool names and definitions, the same
content blocks, `artifact` and error status, and the same failures. `conformance/check_mcp.py`, run by
`scripts/check.sh`, compares both on local servers, then attacks the Blood side; `src/mcp_probe.blood` is a working
example of the wiring. A program plugs it in like this:

```blood
let client = deepagents.mcp.Client.connect(deepagents.mcp.parse_servers(settings)?)?   // {"name": {"command", "args"} or {"url"}}
let tools = client.with(|c| c.tool_specs())                                            // add to the agent's tools
provide { ...model layers, base Tools layer... } {
    provide { deepagents.langchain.Tools.Mcp(client) } {                               // Filesystem and Task go inside this
        ...run...
    }
}
deepagents.mcp.Client.close(move client)                                               // on every path
```

It needs an `http.Client` (with `allow_http` and `allow_private_ips` for a local server), even for stdio servers only.
With `create_deep_agent_with`, put the specs in `Options.tools`, so subagents get them, and provide `Tools.Task` inside
`Tools.Mcp`, as the probe does. A program with no other tools can use `Tools.Unhandled` as the base.

Gaps:

- Tools only: no resources, prompts, elicitation, sampling, callbacks, interceptors, or SSE and WebSocket transports.
- `structuredContent` is not validated against a tool's `outputSchema`; only its presence is checked.
- No standalone `GET` stream, so a server cannot speak outside a request, and a cut reply stream is not resumed with
  `Last-Event-ID`. A server's notifications are ignored, `tools/list_changed` included.
- A redirect is followed only as a 307 or 308 on the same server. No OAuth, proxies or client certificates.
- `resource_link` addresses get `AnyUrl`'s lower-case scheme and host and trailing slash, not its percent-encoding or
  default-port removal.
- The text of a transport failure differs from `httpx`'s. A JSON-RPC error, a lost connection and a timeout read as
  upstream's.
- A stdio server that does not exit when its stdin closes is killed after 2 s, without a `SIGTERM` first.
- Calls to one stdio server take turns, where upstream runs them side by side in a process each. When one runs out of
  time, those already waiting fail with it.
- One server's tool schemas may inline to at most 16 MiB of text and a million values, and its whole tool list may be
  no larger than one message. Upstream has no limit.

## Packaging

`pip install` of the wheel replaces PyPI's `deepagents` with no code change: the same import name, dependencies and
extras, Python 3.11 and up. It holds the Python surface of `conformance/shim` and the Blood binary as
`deepagents/_bin/deepagents`. Nothing is published.

```sh
scripts/build_wheels.sh                  # release wheels for Linux x86_64 and aarch64 into dist/ (Docker; glibc 2.34)
blood build && scripts/build_wheel.py    # a wheel of this machine's own build, for trying it here
pip install dist/deepagents-*.whl
```

`conformance/check_wheel.py`, run by `scripts/check.sh`, installs a wheel into a clean environment and runs
`conformance/wheel_app.py` there and on upstream: the results and every model request must be the same.
`conformance/check_swap.py` and `conformance/check_api.py` check the drop-in itself: applications on both packages and
their threads moving between them, and the public API surface against upstream's. `docs/COMPATIBILITY.md` lists every
known way a swap can break, worst first, and `conformance/api_gaps.json` is the checked-in list of API gaps.

Gaps:

- Linux with glibc, or macOS, where the wheel is built on the machine that uses it. There is no Windows or musl (Alpine)
  wheel. The full test gate runs on Linux only.
- The version is `0.7.58+blood`. It satisfies every specifier on upstream's `0.7.58`, and pip does not take it for the
  build PyPI has. PyPI refuses such a version, so it goes to a private index or is installed from the file.
- Names that are still stand-ins, raising `NotPortedError` when used: `TaskEvent`, the filesystem tools' argument
  schemas, `ExecuteArtifact`, `normalize_read_bounds`, `build_grep_results_dict`, `MemoryStateUpdate`,
  `private_state_field_names` and the two process readers.
- A package root or ported module answers any other unknown name with a stand-in, where upstream raises
  `AttributeError`. `import` of an unknown module fails as upstream's does.
- Everything listed as partial or not ported in this file is so in the wheel too.
- Each run starts or reuses a Blood process (see "Streaming"), about 44 MB on disk, 17 MB in the wheel.
- `docs/COMPATIBILITY.md` has the rest of what a swap meets, from the API comparison in `conformance/check_api.py`.

## Backends

| upstream module | lines | status | notes |
|---|---|---|---|
| `backends/utils.py` | 1353 | ported | `src/backends` |
| `backends/protocol.py` | 1080 | ported | `src/backends/protocol*.blood`: result types, read window checks, the `BackendProtocol` and `SandboxBackendProtocol` services with unimplemented defaults, the async grep time limit and cap, support for backends with older signatures, and transfer error codes |
| `backends/filesystem.py` | 1752 | ported | `src/backends/disk*.blood`; 33 tests out of reach, listed below |
| `backends/state.py` | 380 | ported | `src/backends/state*.blood`; the `StateFiles` service stands in for LangGraph's state, which the agent runtime will provide. |
| `backends/store.py` | 744 | ported | `src/backends/store*.blood`; the `Store` service calls the host's LangGraph `BaseStore` over RPC, and `Store.Native` keeps items itself, in memory or in an SQLite file, with `InMemoryStore`'s ordering and namespace checks (`store_native.blood`; no vector search, filters or TTL). `test_store_backend_namespace_is_required` passes on Python's own argument check. `conformance/check_store.py` covers malformed items, odd namespaces and names that are not UTF-8 |
| `backends/composite.py` | 1024 | ported | `src/backends/composite*.blood`: routing and merging over the dicts of results, called back to the client's backends over RPC, and `BackendProtocol.Composite` for Blood's own; `conformance/check_composite.py` compares random sessions with upstream. Gaps below |
| `backends/local_shell.py`, `_posix_process.py` | 820 | partial | `src/backends/local_shell*.blood`, `posix_process.blood`; 76 of 96 tests pass. Native commands run in their own session with bounded capture, and a guard process kills them if the Blood worker dies. The 20 other tests replace Python internals, see below. Gaps: see "Shell gaps". |
| `backends/sandbox.py` | 2182 | ported | `src/backends/sandbox*.blood`: the remote scripts are upstream's text, the parsers and the capture wrapper are Blood, and a sandbox supplies `SandboxBackendProtocol` and `SandboxTransfers`; differences and unreached tests are listed below |
| `backends/langsmith.py` | 352 | ported | `src/backends/langsmith.blood`, over a `LangSmithSdk` service; see "Hosted backends" |
| `backends/context_hub.py` | 729 | ported | `src/backends/context_hub.blood`, over a `Hub` service; see "Hosted backends" |
| `backends/_windows_process.py` | 141 | to do | Blood 0.0.28 ships for Windows, but this repo does not test there |

## Agent and middleware

| upstream module | lines | status | notes |
|---|---|---|---|
| `graph.py`, `_tools.py`, `_excluded_middleware.py` | 1450 | partial | `src/graph.blood` merges the caller's middleware by name. The main stack fills the four prompt-caching slots and the `UnsupportedContentMiddleware` and `ModelRefusalMiddleware` slots, and appends `_ToolExclusionMiddleware` when `Options.excluded_tools` is set; `graph_tests.blood` checks the stack. `invoke` and `ainvoke` raise `NotPortedError` before running any hooks if an unported default remains. `conformance/test_runtime.py` exercises the runtime with explicit replacements, including concurrent calls and typed context, and `conformance/test_agent_semantics.py` runs the same checks on upstream and on Blood. `create_deep_agent` fills the `MemoryMiddleware` slot when `memory` is passed (after prompt caching, before `UnsupportedContentMiddleware`, and in forked subagent stacks), fills the `SkillsMiddleware` slot for `skills`. `graph_id` specs get the async subagent middleware. `interrupt_on` goes to the main agent and to subagents without their own. It resolves model names and applies harness profiles. A `ToolSearchMiddleware` of the caller's runs after the skills and reaches the general-purpose subagent, forks and subagents without tools of their own; `bind_backend` middleware get the backend; the agent carries upstream's default run metadata. `conformance/check_graph.py` compares every stack, the offered tools and the system prompt with upstream on 77 sets of options. `agent` answers `config`, `nodes` and `stream_channels`, but has no `stream` or graph object |
| `_models.py` | 212 | ported | `src/_models.blood`: model resolution specs, identifiers, providers, Bedrock detection and spec matching. The client reads the model object and calls LangChain's `init_chat_model` |
| `middleware/filesystem.py`, `_fs_interrupt.py`, `permissions.py` | 4312 | ported | `src/middleware/filesystem*.blood`, `fs_*.blood`, `permissions*.blood`: the eight tools, the prompt, tool filtering, permission rules and eviction, over any `BackendProtocol` layer; gaps below |
| `middleware/_message_eviction.py`, `_overflow_clip.py`, `_blob_offload.py` | 858 | ported | `src/middleware/message_eviction.blood`, `overflow_clip.blood`, `blob_offload.blood` |
| `middleware/unsupported_content.py` | 215 | partial | `src/middleware/unsupported_content.blood` and `block_translators.blood`: LangChain's v0, OpenAI, Anthropic, Google GenAI and Bedrock input translators, profile and tool-message gates, OpenAI Responses inline-document MIME allowlist and placeholder text; `conformance/check_small_middleware.py` compares the normalized blocks and OpenAI request payload with upstream. Remaining end-to-end tests wait for profile wiring and subagents |
| `middleware/_video.py` | 404 | ported | `src/middleware/video.blood`: the sampling window, frame choice, caps, error text and what `read_file` answers. PyAV and Pillow decode and encode in the shim; a Blood program uses FFmpeg and libjpeg through `native/video.c` |
| `middleware/subagents.py` | 1191 | partial | specs, the `task` tool, isolated, forked and compiled subagents, parallel calls and the state that crosses are in `src/middleware/subagents.blood`; `Tools.Task` in `task_tool.blood` runs them with no host, as `deepagents run` does. Gaps below |
| `middleware/async_subagents.py`, `_parent_notifier.py` | 1912 | partial | `src/middleware/async_subagents.blood`, `async_notify.blood`, `agent_protocol.blood`: the five tools, the pull hooks, notifications, the parent notifier and an HTTP Agent Protocol client; `create_deep_agent` routes `graph_id` specs under the shim. `conformance/check_async_subagents.py` compares 25 steps with upstream over HTTP and attacks the client. Gaps below |
| `middleware/summarization.py` | 2715 | ported | in the stack. Not translated: the OpenAI Responses and Anthropic MCP server-tool blocks, citations. `Middleware.Summarization` keeps the history in the state, `Middleware.SummarizationOnBackend` in the agent's backend, as `deepagents run` does |
| `middleware/skills.py`, `_skill_tools.py` | 1790 | ported | `src/middleware/skills*.blood`, `skill_tools.blood`, `skill_yaml*.blood`, `skill_chars.blood`: loading, `yaml.safe_load` as PyYAML reads it, the prompt, pinning, permission checks and skill tools, over any `BackendProtocol` layer. `create_deep_agent(skills=...)` fills the slot for the main, general-purpose, forked and declarative agents. Gaps below |
| `middleware/memory.py` | 434 | ported | `src/middleware/memory.blood`, `memory_rpc.blood`: prompt, validation, HTML-comment stripping that keeps Markdown code, loading from a backend or state files, Anthropic cache breakpoint on the memory block, and the `create_deep_agent` memory slot (including forked subagent stacks). `memory_tests.blood` covers edge cases; the `create_deep_agent` wiring is in `_on_backend` |
| `middleware/rubric.py` | 1439 | partial | `src/middleware/rubric*.blood`: the grading loop, verdict rules, transcript and payload, revision prompt, error text, and a `Middleware.Rubric` layer for Blood's runtime; of its 122 tests 118 are recorded `pass` and 4 `vacuous` (pydantic or Python alone decides them: a missing `model` argument, two missing required fields and a dropped `gap`). `Grader.Agent` runs the grader on Blood's runtime; under the shim it is LangChain's `create_agent`, see "`middleware/rubric.py`" below |
| `middleware/patch_tool_calls.py` | 52 | ported | `src/middleware/patch_tool_calls.blood` |
| `middleware/_prompt_caching.py` | 226 | partial | `src/middleware/prompt_caching.blood` and the default stack: Anthropic, Bedrock and OpenAI edits, including OpenAI gateway Anthropic `prompt_cache_key`. Fireworks is a no-op because the runtime carries no thread id; lazy provider discovery and provider SDK imports stay in the shim |
| `middleware/_tool_exclusion.py` | 101 | ported | `src/middleware/tool_exclusion.blood`, wired to the resolved harness profile's `excluded_tools`. |
| `middleware/_tool_disclosure.py` | 213 | partial | `src/middleware/tool_disclosure.blood`: anchors, insertion points, binding, schema rejection, inline blocks and `disclose`. `Wire.tool` gives each host tool its converted OpenAI tool definition so the Blood block builders see its real schema; provider warnings stay in the shim, and skill-driven disclosure waits for `SkillsMiddleware` |
| `middleware/_utils.py` | 85 | ported | `src/middleware/utils.blood`: `append_to_system_message` |
| `middleware/_state.py` | 49 | to do | |

### Hosted backends

`ContextHubBackend` and `LangSmithSandbox` reach LangSmith through a service, `Hub` and `LangSmithSdk`. Their one layer
is the RPC client's: `langsmith`'s `Client` or `Sandbox` object. Gaps:

- No Blood layer speaks LangSmith's HTTP API, so `deepagents run` and a Blood program cannot use either backend without
  writing one. Nothing here was run against LangSmith.
- A `ContextHubBackend` keeps one `deepagents rpc` process for as long as it lives, since the cache and the batch queue
  are its state.
- Upstream's worker thread is gone: the caller that gets the lock commits the waiting batch. A backend never read or
  written again holds nothing unsent, as upstream's.
- Follow-up from review: the `deepagents rpc` process's arenas grow under heavy writes. Cap them with `mallopt`.

### `middleware/skills.py`

`skill_yaml_scan.blood` and `skill_yaml_parse.blood` are PyYAML's scanner, parser and composer, so what is YAML is
decided as upstream decides it.

`deepagents.middleware.yaml_safe_load` gives the same reading to Blood callers as JSON; `check_skills.py` compares it with
PyYAML.

`conformance/check_skills.py` gives upstream and Blood the same frontmatter (1,500 random scalars among it), skill names,
source paths and prompt templates, and finds no difference in the metadata, the warnings or the system prompt.

The tests that still fail stop outside this module. 220 of the 220 tests in `test_skill_tools*.py`,
`test_skill_tool_resolver.py` and `test_pinned_skills.py` pass.

Gaps:

- A YAML error is logged in Blood's words, not PyYAML's.
- Blood refuses some documents that PyYAML loads, and logs them as invalid YAML: nesting past 100 levels, more than
  500,000 values or 16 MB of scalar text built through aliases, a recursive alias, a mapping read as a scalar
  through its `=` key, a `%` escape in a tag that is not ASCII, a surrogate escape, an integer past 64 bits, a
  `!!int` or `!!float` written with characters that are not ASCII, and the `!!binary`, `!!set`, `!!omap` and
  `!!pairs` tags.
  A same-named skill from a lower-priority source is then used in its place.
- `create_deep_agent(backend=...)` puts the shim's `FilesystemMiddleware` and `SkillsMiddleware` over that backend. A
  Blood caller's `Options.skills` reads the backend `Options.files` tells of, as `deepagents run` does.
- A Blood caller's skill tools are resolved by exact name only; a resolver function is the RPC client's.
- `system_prompt` templates take named fields, `{{` and `}}`. A conversion or format spec raises `NotPortedError`.

`conformance/check_run.py` compares `deepagents run` with upstream on requests, answers and files.
`conformance/fuzz_run.py` does so on random conversations, error texts included. What it found and leaves:

- `NaN` and `Infinity` in a call's arguments make the call malformed. Python reads them, and the tool then refuses the type.
- A `.pptx` and other documents OpenAI's Responses API takes are described in words to the models Blood reaches that way,
  where Python attaches the file.
- Arguments nested more than about 100 levels deep are malformed too. Python takes close to 1000.
- An empty entry in `MEMORY` or `SKILLS`, as in `:/notes.md`, is skipped. In Python an empty source fails.
- A reply whose `role` is text other than `assistant` ends the turn in Python, which drops its tool calls. Blood reads it
  as the assistant's.
- A `finish_reason` that is a list, and token counts that are text, are a `TypeError` in Python. Blood goes on.
- With a checkpointer, Python cannot save a call with an integer past 64 bits and fails. Blood goes on.
- When a directory deep in a tree cannot be listed, `delete` leaves the whole tree. Python has deleted some of it by then.
- Questions of parallel subagents are listed in the order of their calls. Python lists them as they come.

Gaps in the small middleware:

- Fireworks prompt caching is intentionally a no-op. Upstream sets a prompt-cache affinity from the run's thread id; Blood's runtime does not carry a thread id yet. Anthropic, Bedrock and OpenAI caching are applied by `src/middleware/prompt_caching.blood`; the Fireworks slot stays in the stack so a caller can replace it by name.
- `ModelRefusalMiddleware` is ported in `src/middleware/model_refusal.blood` and in the default stack. It catches Anthropic refusal blocks and `stop_details`, OpenAI refusal blocks and `additional_kwargs.refusal`, and Google GenAI finish/block metadata, with the exact upstream error text and the refusing message attached as `ModelRefusalError.raw_message`. Structured-output refusal handling is unchecked while `create_agent` structured output is unported.
- Tool disclosure schema conversion uses the host's provider converters in the shim; Blood decides placement, binding, rejected root combinators and inline block shape. 
- `deepagents run` applies the built-in harness profile of `MODEL` (`graph.with_builtin`), Nemotron 3 Ultra's middleware
  included (`src/middleware/nemotron_layers.blood`). `nvidia:` models go over the OpenAI layer: `check_run.py` compares them with a `ChatOpenAI` that answers to the
  `nvidia` provider, not with `ChatNVIDIA`, so what only `ChatNVIDIA` puts on the wire is unchecked. A profile for an
  `openrouter:`, `together:`, `nebius:` or `fireworks:` spec of the same model is found, but the whole spec is sent as
  the model's name.
- `create_deep_agent` resolves model names through provider profiles and applies the harness profile: base prompt, suffix, tool descriptions, excluded tools and middleware, extra middleware and the general-purpose subagent. Upstream tests that patch `deepagents.graph.create_agent` or the middleware classes cannot pass, because Blood runs the agent loop itself. `conformance/check_graph.py` checks what they read.

### Flaky checks

- Follow-up: `check_streaming.py` failed once in a full gate, on a race when a stream's reader leaves early.
- Follow-up: `fuzz_run.py` leaves out `anthropic:` models. They go over the Messages API now, which its scripted model
  and its Python side do not speak. `check_run.py` still compares whole conversations over it.

### The native store

- Follow-up from review: deleting a directory of 3000 files from the SQLite store is slow (2.9 s).
- Follow-up from review: a database refused for a foreign `store_items` table is still switched to WAL.

### `backends/composite.py`

`deepagents run` wires `BackendProtocol.Composite` from `CONFIG_FILE` (`src/run_config.blood`,
`src/middleware/configured.blood`); `conformance/check_backends.py` compares whole runs with upstream. Gaps:

- A route or the default is disk, state, a `Store.Native` namespace or `Mount.Outer`, the one backend provided around it.
  There is no second sandbox and no nested composite, and `CONFIG_FILE` has no `artifacts_root`.
- A negative `max_count` slices from the end over a backend in the client, as upstream does. Blood's own disk, state and
  store backends take it as zero.

### `middleware/filesystem.py`

`conformance/check_filesystem.py` makes the same random calls to upstream and to Blood, on a disk, and compares tool
definitions, results, refused arguments, model requests and stored messages. It finds no difference.

The tests that still fail stop at something else. In `test_middleware.py`, 6 call `StoreBackend._search_store_paginated`,
a private Python helper that Blood's store does not have.

Gaps:

- A Blood program (`deepagents run` with `VIDEO=1`) decodes with `native/video.c`, which makes PyAV's and Pillow's calls on the machine's FFmpeg and
  libjpeg. It loads them when it first needs them: a build without their headers, a machine without the libraries and
  macOS read a video as upstream does without its `[video]` extra. `conformance/check_video.py` compares both the shim
  and this decoder with upstream on real clips, and `fuzz_video.py` attacks the decoder.
- That decoder runs the machine's FFmpeg, where PyAV brings its own, so pictures can differ a little between versions.
  With FFmpeg 6.1 beside PyAV's 8, 8 bit H.264, H.265, VP9, AV1, MPEG-2, MJPEG, GIF and FFV1 clips gave the same bytes,
  and 10 bit H.264 pictures differed by about 4 levels in 256.
- Follow-up from review: Blood keeps the compiled `native/video.c` without tracking the system headers, so a build made
  before FFmpeg's headers were installed stays a stub until `~/.cache/blood` is removed.
- A video that names another file or address, such as a playlist, does not get it opened. PyAV may open it.
- Containers outside the list in `native/video.c` are refused as invalid data. PyAV opens more.
- Under the shim, a video crosses between the client and Blood as base64 text, and Blood asks the client for each decoded frame, so a
  read takes more memory and time than upstream's.
- A long message's media in the input formats of OpenAI's Responses API, Google or Bedrock comes back as LangChain's
  `non_standard` block, where upstream converts it.
- `ls` shows the entries above the error when a sandbox or store left out names that are not UTF-8.

### `middleware/rubric.py`

`conformance/check_rubric.py`, run by `scripts/check.sh`, compares the shim with upstream on transcripts, payloads,
evaluations, events, logs, diagnostics and whole fake-model runs under `create_agent` and `create_deep_agent`.

Gaps:

- On Blood's runtime the grader is `Grader.Agent` (`rubric_grader.blood`): `create_agent` with `GraderResponse` as
  structured output, refused replies worded as pydantic 2.12 words them. `RUBRIC` of `deepagents run` uses it, and
  `check_run.py` compares its requests with upstream's. Under the shim the grader is still LangChain's `create_agent`,
  since it takes the caller's Python tools, middleware and schemas.
- On Blood's runtime there are no `rubric_evaluation` stream events or grader tokens in `EVENTS`, no `on_evaluation`
  callback, grader tools, grader middleware or message preparation hooks. `deepagents run` prints none of the grading
  logs, and has no setting for another grader model or `max_iterations`.
- The diagnostic label searches LangChain's model table with `rubric_regex.blood`, which refuses syntax the table
  does not use today (lookarounds, lazy repeats, `\w`) and a search over a million steps, and then reports
  `unknown` where upstream may still answer.
- The 7 `TestRubricMiddlewareEndToEnd` tests pass `checkpointer=` to `create_deep_agent`, which is not ported.
- `resolve_model` is not ported: a grader given as a name raises `NotPortedError`. A model object is used as it is.

### `middleware/memory.py`

Memory is all in Blood. The HTML comment stripper is a scanner, not a regex, and `memory_tests.blood` compares it with
upstream's cases for inline spans, fenced blocks, list-nested fences, unclosed fences and unclosed comments.
`conformance/check_memory.py`, run by `scripts/check.sh`, compares the shim with upstream on 1019 comment cases,
sync and async loading (including invalid UTF-8 exceptions, missing files and download errors) and 51 template cases.
The formatter handles `!s`, `!r`, `!a`, alignment, fill, width, precision, integer indexing, `__class__`, nested spec
fields and Python's common parse errors; other attribute access and the rest of Python's format mini-language stay a
gap. Blood also tests the comment-only and whitespace-only sources, malformed templates, zip-length and download
errors, invalid UTF-8, and the Anthropic block tag with and without a prompt.

`create_deep_agent(memory=..., backend=...)` puts the shim's `MemoryMiddleware` over that backend, as it does for skills.
`create_deep_agent` reads memory from the backend when `Options.files` names one, as `deepagents run` does.

### Threads

`conformance/test_checkpoints.py` runs the same checks on upstream and on Blood. `conformance/check_threads.py` kills
workers at random moments and goes on with their SQLite thread in another process. A tool call that finished is not run
again; one that was cut off is. A model's reply that was recorded is not asked for again. Every row of the file has a
checksum, and a row that was changed from outside is refused.

Only one process runs a thread of an SQLite file at a time. Another waits up to 5 s for its turn, and its answer is
refused if the thread moved on by then. Runs on a client's own checkpointer have no such guard, as upstream.

A thread moves between the two packages. What a client's checkpointer holds is LangGraph's own format: checkpoint ids
are UUIDs of version 6, task ids are LangGraph's xxh3 ids, channel versions are in whatever number or text form the client's
checkpointer counts in, and the tool calls to run (`Send`s), the channel versions seen and the writes that lead to the
next node are kept as LangGraph keeps them. Channels stored as deltas are put together from their writes. A thread saved by
upstream continues on Blood and one written by Blood continues on upstream, on `InMemorySaver`, LangGraph's `SqliteSaver`
and `PostgresSaver`, and a counting saver. `conformance/check_swap.py` runs whole conversations on both packages and moves
them between sides turn by turn; `docs/COMPATIBILITY.md` lists every difference a swap can meet. A task's question inside
an agent run as a plain node of another graph is answered through the parent's scratchpad, as LangGraph hands it down.

A checkpoint keeps the channels the running agent does not declare, so a later agent that does finds them;
`get_state` leaves them out. So `MEMORY` and `SKILLS` read before a turn without them are used again afterwards, not
reloaded, even if the files changed. Upstream does the same with `InMemorySaver` and reloads with `SqliteSaver`.

Gaps:

- `invoke` with a `Command` that has `goto`, `graph` or `update` raises `NotPortedError`.
- `HumanInTheLoopMiddleware` in `per_call` mode runs only as the caller's own Python object.
- The SQLite file is Blood's own format, not that of LangGraph's `SqliteSaver`, and refuses values that only Python can
  hold.
- `deepagents run` keeps threads with `CHECKPOINTS`, or in memory when only `INTERRUPT_ON` is set. It cannot start from
  an older checkpoint, and `when` and callable descriptions in `interrupt_on` need Python.
- A client's checkpointer gets the whole conversation with each change of it. Upstream's `DeltaChannel` stores only what
  was added: 129 KB against 1.6 MB after 40 tool turns. `test_files_not_in_channel_values` fails for this.
- Questions of parallel subagents come in the order of the calls; upstream has them in the order they come in. Answer them
  by id.
- Follow-up: upstream fails a run whose gated tool call has no id. Blood goes on, and one rejection then answers every
  call without an id, so an approved one among them does not run. No rejected call runs.
- As upstream, an `edit` decision on a call with an empty id is ignored and the model's own call runs.
- Follow-up from review: `update_state` without `as_node` can pick another next node than upstream.
- Follow-up from review: a said block that upstream refuses before any request (a text block without `text`, a dict
  without `type`, an `image_url` block without an address) is sent on to the model.
- Follow-up from review: a plain resume with no open question does not reach the approvals of parallel subagents. Each
  asks again, where upstream gives the answer to the first that asks. Nothing runs unapproved.

Gaps in subagents:

- A Blood program applies a harness profile with `graph.with_builtin`, which reads the `task` description and the
  general-purpose subagent's description and prompt, not its `enabled: false`. No built-in profile sets that; a
  caller's own profile is the RPC client's, where all of it applies.
- The shim still does what needs the Python objects: it invokes or streams a caller's runnable inside a LangSmith
  tracing context, compares state values for unchanged keys, serializes a structured response, reads a message's
  `content_blocks` for a refusal, declares the `task` tool and the middleware hooks, and builds the spec dicts from
  Blood's plan.
- `test_create_sub_agent_defaults_to_no_system_prompt` patches LangChain's `create_agent`, which Blood replaces; the
  Blood test of `create_deep_agent_with` in `subagents_tests.blood` covers the standalone path.

Gaps in the permission rules:

- Over the default state backend the rules of `create_deep_agent(permissions=...)` go to Blood's own middleware, per
  stack and per invoke, and the shim's `nodes` shows a `FilesystemMiddleware` declaring them for upstream's tests.
  `conformance/check_permissions.py`, run by `scripts/check.sh`, compares such runs with upstream.
- Nothing upstream runs here covers resolving links behind a composite backend, or the check for whether a delete target
  has descendants. `permissions_tests.blood` does.
- Where wcmatch writes a regular expression that Python's `re` refuses, as for `[a-[:alpha:][:alpha:]]`, Blood fails with
  the same reason but without `re`'s position in that expression. The shim raises it as `RuntimeError`, not `re.error`.
- A bracket with a backwards range right after another whose end was escaped, such as `[b-\a-A]`, loses its `[` in wcmatch
  and is read as an arbitrary regular expression. Blood refuses the pattern, so a check fails instead of allowing.
- Python gives up on braces nested about 490 deep, and on about 990 groups in a row. Blood keeps the first limit only.
- A short brace pattern with long alternatives, such as `{000…01..1000}`, can take gigabytes before Blood answers.
  Upstream does not finish it in any reasonable time either.
- With `virtual_mode=False`, `delete` of a link whose target cannot be examined removes the link. Upstream answers
  `Permission denied` and keeps it.
- A rule's fields must be JSON values to cross the shim, so `operations={"read"}` raises `TypeError` there.

## Profiles and the rest

| upstream module | lines | status | notes |
|---|---|---|---|
| `profiles/harness/harness_profiles.py`, `profiles/_keys.py` | 1432 | ported | `src/profiles`: config checks, `to_dict` and `from_dict`, export, merging, prompt overlay, and the `HarnessRegistry` service with exact, provider and pre-built model lookup |
| `profiles/_builtin_profiles.py` | 258 | ported | `src/profiles/builtin.blood` registers the built-ins; the client loads plugin entry points |
| `profiles/harness/_*.py` (one per model) | 2183 | ported | `src/profiles/builtin.blood`; Nemotron's middleware is `src/middleware/nemotron*.blood`, compared with upstream by `conformance/check_builtin_profiles.py` |
| `profiles/provider/*` | 704 | ported | `src/profiles/provider.blood`: registration, merging, OpenRouter's version check and attribution, NVIDIA's headers and OpenAI's Responses default |
| `_api/deprecation.py` | 114 | ported | `src/_api/deprecation.blood`; `deprecated`, `suppress_langchain_deprecation_warning` and the warning classes are `langchain_core`'s, re-exported by the shim as upstream does; 6 tests out of reach, listed below |
| `_version.py` | 225 | ported | `src/_version*.blood`, with a PEP 440 reader; the shim lists the installed distributions and reads their metadata files, Blood decides the rest |

## Tests out of reach

These replace a piece of upstream's Python while it runs, and Blood has no such piece to replace. Each behaviour is
checked by a Blood test instead, or named here as unchecked. The scoreboard has a test as `na` only when
`conformance/na.json` maps it; the others named here still count as failing.

| upstream tests, in `backends/test_filesystem_backend.py` | what they replace | covered by |
|---|---|---|
| `test_ripgrep_*`, `test_resolve_ripgrep_*`, `test_grep_ignore_case_passes_dash_i_to_ripgrep` | `subprocess.Popen` | `disk_tests.blood`, with a script in ripgrep's place; log messages are unchecked |
| `test_python_search_*error*`, `*_open_failure_*` | `Path.open` | `disk_tests.blood`: "a file that stops being text halfway" |
| `*_mid_iteration_*`, `*_mid_walk`, `test_grep_virtual_mode_sanitizes_*` | `_walk_tree` | `disk_tests.blood`: "a directory that cannot be listed is passed over", and the virtual path check of "a file that stops being text halfway". A walk that fails halfway for another reason is unchecked |
| `test_glob_returns_matches_gathered_before_deadline`, `*_per_line_timeout` | `time.monotonic` | `disk_tests.blood`: "a glob or a built-in search that runs out of time"; that earlier matches are kept is unchecked for `glob` |
| 8 in `TestFilesystemGrepContext`, `test_grep_flags_timeout_*` | methods of the backend | `disk_tests.blood`: the two context tests and the time limit test |
| `test_delete_resolve_failure_*`, `test_delete_unlink_failure_*` | `_resolve_path`, `Path.unlink` | `disk_tests.blood`: a symlink loop and a read-only directory, with upstream's messages |

| upstream tests, in `backends/test_context_hub_backend.py` | what they replace or reach into | covered by |
|---|---|---|
| `test_batch_window_*`, `test_eight_concurrent_*`, `test_mixed_mutations_*`, `test_later_same_path_*`, `test_pending_mutation_*`, `test_conflict_*`, `test_hashless_context_url_*`, `test_hashless_snapshot_*`, `test_hashless_commit_*`, `test_in_flight_failure_*` (11) | the backend's `_mutations` queue, `_worker` thread and `_cache` | `context_hub_tests.blood`; `conformance/check_hosted.py` runs 400 writes at once |
| `test_worker_start_failure_cleans_mutation_state` | `threading.Thread` | nothing to check: Blood has no worker thread |

| upstream tests, in `_api/test_deprecation.py` | what they replace | covered by |
|---|---|---|
| `TestResetDeprecationDedupe::*` (4), `test_dedupe_reset_fixture_is_autouse` | the `warned` closure cell of a function wrapped by `langchain_core`'s `@deprecated` | unchecked; Blood has no decorator yet, and the warn-once flag comes with its first user, `get_default_model` in `graph.py`. The shim's `reset_deprecation_dedupe` does nothing; two of these pass without reaching Blood |
| `test_conftest_dedupe_targets_cover_known_deprecations` | upstream's conftest finds `get_default_model` by that closure cell | unchecked, as above |

`test_ripgrep_streaming_below_cap_not_truncated` and `test_ripgrep_streaming_exact_cap_not_truncated` replace
`subprocess.Popen` too, but pass anyway: the files they write already give the answer the fake process would.

Tests of the local shell and its pipe reader whose behaviour is covered are `na` on the scoreboard, mapped in
`conformance/na.json`. These still fail:

| upstream tests, in `backends/test_local_shell_backend.py` | why they are not `na` |
|---|---|
| `*_cancellation_after_output_stops_descendant` | a real difference: once the shell is reaped, Blood does not signal its process group again, so a cancellation that arrives after the output leaves a background process running. Upstream kills it |
| `*_cleanup_errors_preserve_interrupt`, `*_timeout_reports_incomplete_cleanup*` | a kill or a reap that fails is not checked: Blood has nothing that makes them fail in a test |
| `*_cleanup_shares_one_deadline[0.3-OSError]` | a drain that fails with an I/O error is not checked |
| the other `*_cleanup_shares_one_deadline*`, and `test_cleanup_drain_and_reap_share_deadline_with_open_writer` in `test_posix_process.py` | no test checks that cleanup, drain and reap share one deadline |
| `*_repeated_cancellation_still_tracks_the_worker` | the warnings upstream logs when cleanup outlasts the grace period are not ported |
| `*_timeout_after_complete_cleanup[True]` | the Windows branch is not ported |

| upstream tests, in `test_subagent_refusal.py`, `test_end_to_end.py`, `middleware/test_skill_tools_payload.py` | what they replace or wait for | covered by |
|---|---|---|---|
| `test_subagent_refusal.py` | `SubAgentMiddleware`, declarative subagents and structured output | `model_refusal_tests.blood` covers refusal detection and the exact `ModelRefusalError` text |
| `TestMultimodalProfileScrub*` and other binary/image tests in `test_end_to_end.py` | profile-to-middleware wiring and subagents | `unsupported_content_tests.blood` covers block normalization, profile gates, OpenAI file MIME gates and placeholders |
| `middleware/test_skill_tools_payload.py` | `SkillsMiddleware`, the skill tool resolver and skill tools | `tool_disclosure_tests.blood` and `skills_tests.blood`; upstream's end-to-end ones wait for summarization |

In `test_graph.py`, the shim hands `graph.create_agent` the stack Blood assembled for the main agent (each caller's
object, and a declaration for each of Blood's own middleware), so tests that read it see Blood's names, order and
exclusions. Each declarative subagent's spec lists the stack Blood assembles for it (`graph.subagent_stack`, the same
assembly as `graph.create_sub_agent`) the same way. The failing tests read what upstream hands to its own Python, which
Blood does not call:

| upstream tests | what they replace or read | covered by |
|---|---|---|
| `TestSystemPromptAssembly`, `TestUserMiddlewareOverride`, `TestSubagentMiddlewareIsolation`, `TestSkillsMiddlewarePlacement`, `TestToolExclusionWiring`, `TestExtraMiddlewareWiring`, `TestMiddlewareExclusionWiring`, `TestStringFormExcludedMiddleware`, `TestInheritedSubagentExclusionCoverage`, the three `TestSubagent*Resolution`/`*Overrides` classes, `TestBackendBinding`, `TestStateSchema`, `TestToolDescriptionOverrideWiring`, `TestDuplicateToolPromptTrimming` | patch `deepagents.graph.create_agent`, `SubAgentMiddleware` or other middleware classes, and read the mock's arguments | `conformance/check_graph.py`, run by `scripts/check.sh`, compares the same facts with upstream without patching Blood; `graph_tests.blood`. Async subagent exclusion is unchecked, as `create_deep_agent` does not wire them |
| `TestStateSchema::test_declarative_subagent_compiles_with_custom_state_schema` | `get_input_jsonschema` of a LangGraph graph | `check_graph.py`: the custom key is a channel; the graph object is not ported |
| `TestPromptCachingWiring` | `_prompt_caching.import_module`, `resolve_model` and `create_agent`: upstream imports provider middleware lazily, Blood makes the edits itself | `prompt_caching_tests.blood`, `conformance/check_small_middleware.py`, and the class and name exclusions in `check_graph.py`. What upstream does when a provider package lacks its caching module has no counterpart |
| `TestBuildDefaultModelContract::test_get_default_model_emits_langchain_deprecation_warning` | upstream's conftest resets `langchain_core`'s warn-once closure between tests; the shim's reset does nothing | passes run alone; unchecked in a whole run |

No test among these is Windows only.

In `test_end_to_end.py` and `test_middleware.py`:

| upstream tests | why they fail | covered by |
|---|---|---|
| `test_main_agent_streaming_metadata_*` | `stream` is not ported | unchecked |
| `test_messages_uses_delta_channel` | reads LangGraph's `DeltaChannel` object out of the compiled graph | `state_tests.blood`: the delta reducer |
| `test_files_not_in_channel_values` | a real difference in what a client's checkpointer is given, see "Threads" | `conformance/test_checkpoints.py` checks what is read back |
| `test_tool_command_parent_handoff_preserved` | **open gap**: the agent cannot be a node of a LangGraph parent, and a tool's `Command` with `goto` or `graph` raises `NotPortedError` | `agent_tests.blood` checks the refusal, not the handoff |
| `test_search_store_paginated_*` (6) | call `StoreBackend._search_store_paginated`, a private Python helper. Its `filter` argument has no caller | `store_tests.blood`: "a store listing reads every page" and "store deletion spans pages" |

### Shell gaps

- A command or an `env` holding a lone surrogate, which is how Python spells a byte that is not UTF-8, raises
  `UnicodeEncodeError`. Upstream passes the byte on, or answers with an error response. An inherited variable with such
  a byte reaches the command as U+FFFD, so that one bad variable does not stop every command. `std.sys.spawn_io` takes
  only text.
- `env` given as a list of pairs with `inherit_env=True` is a `TypeError`; upstream's `dict.update` accepts it.
- Upstream leaves the command running when a timeout is an integer too large for a float. The port stops it.
- Output encodings other than UTF-8, ASCII, Latin-1, ISO 8859-15 and code page 1252 are a `LookupError` response.
- `logging` records of the backend are not passed to Python.

### `backends/sandbox.py`

Seven tests in `backends/test_sandbox_backend.py` pass without reaching Blood, so the scoreboard does not count them:
they only inspect Python constants or classes. In `test_local_sandbox_operations.py`, 14 tests wait for
`CompositeBackend`.

Values that upstream's own scripts and a sandbox that keeps its contract never produce are handled more strictly than in
Python, because the results are typed:

- a response whose `output` is not text or whose `exit_code` is not an integer or None raises `TypeError`; Python fails
  later, with an error that depends on the operation
- a read whose `content` or window fields have the wrong type is an error result; a null `encoding` reads as `utf-8`
- an edit whose `count` is not a non-negative integer reports no count, and `is_dir` in a listing becomes a boolean
- a grep line number or a capture exit code must be plain ASCII digits that fit 64 bits, with no `_`; a line number below
  zero is not a match
- JSON with `NaN` or `Infinity` does not parse
- `max_count`, `timeout` and the capture sizes must be integers of 64 bits, so a `timeout` of 2.5 raises `TypeError`; a
  negative `max_count` means 0, and a read offset past 64 bits is held to the largest one

The timeouts of `agrep` and `aglob` run in the shim's event loop, since the sandbox is a Python object there. The shim
passes the limit, which upstream's tests change, and Blood words the answer. A Blood caller has no such limit until the
agent runtime needs one.

`conformance/check_sandbox.py` covers what a Python subclass may do that upstream's tests leave out.

### File names that are not UTF-8

Python spells such a name with lone surrogates (`surrogateescape`), which Blood text cannot hold. It is never replaced,
because the replaced name can belong to another file:

- a request that holds one, in a path, a command or content, raises `UnicodeEncodeError` before Blood sees it. Upstream's
  `delete` accepts such a path and removes the file; ours refuses. Only content the state and store backends are about to
  store is repaired, as upstream does
- a sandbox `ls` leaves the name out and says so in `error` next to the other entries; `glob` leaves it out, warns and
  reports `unreadable`. Upstream lists it
- the filesystem backend's `ls` and `glob` leave it out without saying so. Upstream lists it
- a store key that holds one is left out of `ls`, which says so in `error`, of `glob`, which reports `unreadable`, and of
  `grep`, which sets `truncated`. Deleting a directory above it removes it. Upstream lists it and can read, edit and
  delete it by name
- stored content that holds one, which upstream's own writes never leave, raises `UnicodeEncodeError` from the store
  backend's `read`, `edit`, `write` and any `grep` that reaches it. Upstream allows these. `delete` still removes it
- a namespace component that holds one raises `UnicodeEncodeError`, a `ValueError`, with other text than upstream's
- command output that a sandbox decoded with `surrogateescape` raises `UnicodeEncodeError`, after the command has run

`test_messages_reducer.py` builds a `StateGraph` of LangGraph's own and never calls the SDK, so its 6 tests stay
`vacuous`. `src/langchain/state_tests.blood` checks the same message ids and removals on Blood's reducer.

## Examples

Upstream's `examples/`, each a package of the workspace under `examples/`, with its assets.
`conformance/check_examples.py` compares each with upstream's program on the fake model.

| upstream example | status | notes |
|---|---|---|
| `text-to-sql-agent` | ported | with `SQLDatabaseToolkit` over `bsqlite`; differences in its README |
| the others | to do | |

SDK gaps the ports met:

- `run.converse` builds its agent with OpenAI's model facts and profiles, so an example cannot run on Anthropic's
  models, which most of upstream's use.
- There is no public way to give `run.converse` subagents, a system prompt or middleware.

## Phase 2

Deep Agents Code (`libs/code`), the terminal agent of about 255,000 lines, starts after the SDK reaches parity.

Every other upstream package is a Blood package at its upstream path under `libs/`, each with its own module table
in its `COMPONENTS.md`: [code](../libs/code/COMPONENTS.md), [acp](../libs/acp/COMPONENTS.md),
[evals](../libs/evals/COMPONENTS.md), [talon](../libs/talon/COMPONENTS.md), and the partners
[daytona](../libs/partners/daytona/COMPONENTS.md), [modal](../libs/partners/modal/COMPONENTS.md),
[quickjs](../libs/partners/quickjs/COMPONENTS.md), [runloop](../libs/partners/runloop/COMPONENTS.md) and
[vercel](../libs/partners/vercel/COMPONENTS.md). `conformance/packages.py summary` gives their test counts;
[`libs/README.md`](../libs/README.md) says how they are laid out.

## `middleware/async_subagents.py`

- `graph.Options.async_subagents` adds the five tools to `create_deep_agent`, run by `Tools.AsyncSubagents`
  (`async_layers.blood`); `deepagents run` takes them from `ASYNC_SUBAGENTS_FILE`, and `check_run.py` compares both
  sides' model and server requests. These are `invoke`'s calls: Blood's runtime does not check tasks before or after a
  model call as `ainvoke` does, so a finished task is learned of by `check_async_task` or `list_async_tasks`. A spec
  without a `url` is refused, the parent notifier slot passes through, and a forked launch sends evicted results as they
  are in the conversation.
- With a saved thread, `deepagents run` sends its ID as `parent_thread_id` and `deepagents_parent`.
- A malformed reply is reported in other words than upstream's: `null`, a list, text or an empty body where an object
  is expected reads as a missing `'status'` or `'thread_id'`, a run status that is not text is turned into text, and a
  lone surrogate escape in a reply is accepted as a replacement character, where upstream's tool fails.
- A forked launch leaves out fields that upstream sends as `null` in `response_metadata`, such as
  `completion_tokens_details`, `stop_details` and `container`.
- `AgentProtocol.Http` has no ASGI transport. A spec without a `url` means the `deployment` address the program gives the
  layer, and is refused without one. It does not retry a failed connection (the SDK retries connecting five times).
- The wording of a failed request follows the SDK's status errors; a transport failure says `Connection error.`.
- A reply that is not JSON fails as the SDK's does, but says `The Agent Protocol server's reply to runs.cancel is not
  JSON.` where upstream repeats its parser's message.
- The API key is replaced with `***` in the message of an error status. A run record's own `error` text, from a
  successful reply, is passed on as upstream passes it.
