# deepagents-blood

A port of LangChain's [deepagents](https://github.com/langchain-ai/deepagents) Python SDK to
[Blood](https://github.com/anomalyco/blood), pinned to upstream 0.7.58 (`a0d4e8c`) and Blood 0.0.28.

It starts in milliseconds and uses about 20 times less memory per agent. It does not make a model answer faster.

**Status: early.** The goal is the whole SDK, measured by upstream's own unit tests run against the Blood binary.
`conformance/run.py --summary` prints how many pass. Most do not yet.

Working today:

- `deepagents run`: the ported `create_deep_agent` with file tools, subagents, summarization, optional planning, memory,
  skills, MCP tools and shell commands, and conversations over several turns, against an OpenAI-compatible model
- the filesystem, state, store, sandbox and local shell backends, permission rules, and the glob, grep, path and pagination code all backends share

Not ported yet:

- the hosted backends
- async subagents and the rubric
- checkpoints and resume, human approval, and streaming to the caller
- the Anthropic model in `deepagents run`: its layer is in `src/model`, but the program only wires the OpenAI-compatible one
- model profiles, but for the context windows of OpenAI models

[docs/COMPONENTS.md](docs/COMPONENTS.md) has the full list.

## Run it

```sh
scripts/setup.sh                                   # Blood, Clang and uv; once
blood build
python3 conformance/fake_model/server.py &         # a scripted model on port 8765; no key, no cost
mkdir -p /tmp/work
ROOT=/tmp/work PROMPT="do the task" ./deepagents run
```

| variable | default | meaning |
|---|---|---|
| `ROOT` | `.` | the directory the file tools see as `/` |
| `URL` | `http://127.0.0.1:8765/v1/chat/completions` | the chat completions endpoint; a failed request is retried twice, as `ChatOpenAI` does. An `https://` address turns TLS on |
| `API_KEY` | `fake` | the key to send. `OPENAI_API_KEY` is not read, so a run never spends money by accident. It is only sent over `https://` or to this machine; any other address is refused |
| `MODEL` | `gpt-4.1-mini` | the model's name. The built-in harness profile of that model applies, as in Python; Nemotron 3 Ultra's is refused |
| `PROMPT` | `do the task` | what to ask |
| `STREAM=1` | off | ask the model for streamed replies |
| `MEMORY` | none | files whose text goes into the system prompt, as `/AGENTS.md:/notes.md` |
| `SKILLS` | none | directories of skills, as `/skills/:/more-skills/` |
| `CONTEXT_WINDOW` | what `langchain-openai` knows of the model | the tokens the model reads; near the limit older messages are summarized and kept in `/conversation_history` |
| `TODOS=1` | off | add the `write_todos` tool |
| `EXECUTE=1` | off | add the `execute` tool. **There is no sandbox:** commands run with your permissions and environment, so they can read `API_KEY` |
| `THREAD=1` | off | one conversation: each stdin line `{"say": TEXT}` is answered by a line `{"answer": TEXT}`; `PROMPT` is not used |
| `MCP_FILE` | none | a JSON file of MCP servers, as `{"mcpServers": {"desk": {"command": "python3", "args": ["server.py"]}, "web": {"url": "https://host/mcp"}}}`. With several, a tool is named `<server>_<tool>`. Servers started by `command` run with your permissions |
| `TOOLS_FILE` | none | a JSON list of tool definitions to send instead of the agent's own, MCP tools included |

A run that fails prints the error on stderr and exits 1.

`scripts/check.sh` runs every check that CI runs. None of them calls a real model.

## Benchmarks

Both sides run the same scripted conversation against the same local server. Medians, on 4 cores. The table was measured before
`deepagents run` moved to the ported runtime, which takes about 1.4 MB and 4 ms of CPU more per agent:

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS |
|---|---|---|
| 1 agent, 5 model calls | 1.75 s / 1.91 s / 115 MB | 5.7 ms / 2.5 ms / 3.0 MB |
| 10 processes | 4.54 s / 17.7 s / 1.1 GB | 29 ms / 24 ms / 30 MB |
| 50 processes | 26.4 s / 104 s / 5.7 GB | 133 ms / 112 ms / 147 MB |
| 50 subagents in 1 process | 2.66 s / 2.95 s / 120 MB | 64 ms / 32 ms / 11 MB |
| 1 agent, each model call takes 500 ms | 4.34 s / 2.01 s / 115 MB | 2.51 s / 3.3 ms / 3.0 MB |
| 50 processes, each model call takes 500 ms | 28.3 s / 105 s / 5.7 GB | 2.54 s / 124 ms / 148 MB |

How to read this:

- **It compares two implementations, not two languages.** Most of Python's time is importing LangChain and LangGraph.
  The Blood port also does less today, because most of the SDK is missing.
- **With a real model the gap in wall time shrinks.** At 500 ms per call, one agent goes from 4.3 s to 2.5 s, and 2.5 s
  of that is the model. Longer calls shrink it further. What stays is startup, memory and running many agents at once.
- Peak RSS for several processes is the sum of each process's peak, so shared pages count more than once.

Run them with `conformance/setup.sh && bench/run.py`. Raw samples are in [bench/results](bench/results).

## Contributing

Read [AGENTS.md](AGENTS.md). Work reaches `main` through a merge queue, and the conformance score only goes up.

MIT, like upstream.
