# deepagents-blood

LangChain's [deepagents](https://github.com/langchain-ai/deepagents) Python SDK, ported to
[Blood](https://blood-lang.org). Pinned to upstream 0.7.58 (`a0d4e8c`) and Blood 0.0.28.

It runs as a single binary with no Python. In the benchmarks below it starts in milliseconds and uses a fraction of
the memory. It does not make a model answer faster.

**Early work, not an official LangChain project.** It has only been run against a scripted model, never a real one.
4,055 of 4,351 upstream SDK unit tests pass.

![Standalone binary against Python](docs/benchmarks.svg)

## Try it (Linux x86-64)

```sh
scripts/setup.sh                                   # pinned Blood, Clang, uv
export PATH="$HOME/.blood/bin:$PATH"
blood build --release                              # ./deepagents
python3 conformance/fake_model/server.py &         # a scripted model on port 8765; no key, no cost
mkdir -p /tmp/work
./deepagents --dir /tmp/work "do the task"
```

`scripts/build_release.sh` packages a tarball with `SHA256SUMS`, and `sh install.sh --release-dir dist` installs it.
Linux arm64 and macOS are not verified for this release.

A real model costs money and needs its address and key:

```sh
URL=https://api.openai.com/v1/chat/completions API_KEY="$OPENAI_API_KEY" ./deepagents "do the task"
URL=https://api.anthropic.com API_KEY="$ANTHROPIC_API_KEY" ./deepagents -m anthropic:claude-sonnet-5-6 "do the task"
```

`https` needs CA certificates, which a bare container such as `ubuntu:24.04` lacks (`apt-get install ca-certificates`).

`scripts/check.sh` runs every check CI runs. Run it as an ordinary user: as `root`, the tests of unreadable files and
directories fail. In a container, also give it an init process (`docker run --init`), or the signal checks see processes
nobody reaped.

## What it does

`create_deep_agent` with file tools, subagents, summarization, planning, memory, skills, MCP tools, shell commands,
human approval, streaming and saved conversations, against OpenAI-compatible or Anthropic models.
`deepagents --help` lists the options.

| variable | default | meaning |
|---|---|---|
| `ROOT` | `.` | the directory the file tools see as `/` |
| `URL` | `http://127.0.0.1:8765/v1/chat/completions` | the chat completions endpoint, or `…/v1/messages` for an `anthropic:` model; a failed request is retried twice, as `ChatOpenAI` does. An `https://` address turns TLS on |
| `API_KEY` | `fake` | the key to send. `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are not read, so a run never spends money by accident. It is only sent over `https://` or to this machine; any other address is refused |
| `MODEL` | `gpt-4.1-mini` | the model's name. `anthropic:NAME` speaks the Messages API, `nvidia:NAME` is `NAME` on an NVIDIA endpoint, and any other is sent as it is to an OpenAI-compatible one. The model's built-in harness profile applies, as in Python |
| `PROMPT` | `do the task` | what to ask |
| `STREAM=1` | off | ask the model for streamed replies |
| `EVENTS` | none | print the run's events as they happen, before the answer: any of `messages` (tokens; turns `STREAM` on), `updates`, `values`, `tasks`, `custom`, `checkpoints` and `debug`, with commas between them. Each is a line `{"event": "messages", "ns": [...], "data": {...}}`; `ns` names the subagent it comes from |
| `MEMORY` | none | files whose text goes into the system prompt, as `/AGENTS.md:/notes.md` |
| `SKILLS` | none | directories of skills, as `/skills/:/more-skills/` |
| `CONTEXT_WINDOW` | what `langchain-openai` knows of the model | the tokens the model reads; near the limit older messages are summarized and kept in `/conversation_history` |
| `TODOS=1` | off | add the `write_todos` tool |
| `RUBRIC` | none | grade each finished answer against this text and send the agent back to work while criteria fail, as upstream's `RubricMiddleware` with the same model as grader, at most 3 gradings |
| `VIDEO=1` | off | let `read_file` show frames of videos, as upstream's `[video]` extra does. It needs FFmpeg and libjpeg, see [SECURITY](docs/SECURITY.md) |
| `EXECUTE=1` | off | add the `execute` tool. **There is no sandbox:** commands run with your permissions and environment, so they can read `API_KEY` |
| `THREAD=1` | off | one conversation: each stdin line `{"say": TEXT}` (or `{"say": [BLOCK, ...]}`, a message content such as text and image blocks) is answered by a line `{"answer": TEXT}`; `PROMPT` is not used |
| `CHECKPOINTS` | none | an SQLite file that keeps the conversation after every step, messages and file contents included. A later process goes on with it, also after a crash; the line `{"continue": true}` takes up a turn that was cut off |
| `THREAD_ID` | `main` | which conversation of that file |
| `INTERRUPT_ON` | none | tools that wait for approval, as `{"delete": true}`; needs `THREAD=1`. A turn that stops prints `{"answer": null, "interrupts": [...]}`, and `{"resume": {"decisions": [{"type": "approve"}]}}` answers it, with `reject`, `edit` and `respond` as in LangChain. When several processes answer one thread, name the question, as `{"resume": {ID: {"decisions": [...]}}}`: an answer without its `id` goes to whatever the thread asks by then |
| `MCP_FILE` | none | a JSON file of MCP servers, as `{"mcpServers": {"desk": {"command": "python3", "args": ["server.py"]}, "web": {"url": "https://host/mcp"}}}`. With several, a tool is named `<server>_<tool>`. Servers started by `command` run with your permissions |
| `CONFIG_FILE` | none | a JSON file that chooses the backend and the permission rules; see below |
| `ASYNC_SUBAGENTS_FILE` | none | a JSON list of async subagents, as `[{"name": "researcher", "description": "…", "graph_id": "research", "url": "https://host"}]`, run on an Agent Protocol server. **The first of `LANGGRAPH_API_KEY`, `LANGSMITH_API_KEY` and `LANGCHAIN_API_KEY` that is set is sent to every listed `url`** that is `https://` or on this machine, as the LangGraph SDK does. A saved conversation also sends its `THREAD_ID` |
| `TOOLS_FILE` | none | a JSON list of tool definitions to send instead of the agent's own, MCP tools included |

A run that fails prints the error on stderr and exits 1.

`CONFIG_FILE` sets `backend=`, `store=` and `permissions=` of `create_deep_agent`:

```json
{"backend": {"type": "composite",
             "default": {"type": "state"},
             "routes": {"/memories/": {"type": "store", "namespace": ["memories"]},
                        "/notes/": {"type": "disk", "root": "/srv/notes"}}},
 "store": {"path": "/srv/store.db"},
 "permissions": [{"operations": ["write"], "paths": ["/memories/**"], "mode": "interrupt"}]}
```

A backend is `disk` (the default; its `root` is `ROOT` unless given), `state`, `store` or `composite`. A store keeps its
items for the run only, or in the SQLite file `store.path`. Permissions are upstream's `FilesystemPermission` rules;
mode `interrupt` needs `THREAD=1`. `EXECUTE=1` needs a disk backend by default. A file with an unknown key, or with a key given twice, is refused.


## Benchmarks

Both sides run the same scripted conversation against the same local model server. No real model was called, so this
is the agent's own overhead. Medians on a 16 vCPU Linux x86-64 machine at `0182c23`; raw samples are in
[bench/results/2026-12-31-release.json](bench/results/2026-12-31-release.json). Run them with
`conformance/setup.sh && bench/run.py`.

**Standalone binary**

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS |
|---|---|---|
| 1 agent | 2.47 s / 3.74 s / 114 MB | 16 ms / 13 ms / 16 MB |
| 10 processes | 3.20 s / 32.64 s / 1141 MB | 38 ms / 129 ms / 159 MB |
| 50 processes | 10.03 s / 157.70 s / 5707 MB | 199 ms / 623 ms / 794 MB |
| 50 subagents in 1 process | 3.35 s / 4.65 s / 120 MB | 86 ms / 229 ms / 46 MB |
| 50 tool turns | 3.03 s / 4.20 s / 115 MB | 74 ms / 52 ms / 16 MB |
| 200 tool turns | 9.99 s / 11.17 s / 117 MB | 502 ms / 430 ms / 19 MB |
| 800 tool turns | 102.32 s / 103.16 s / 121 MB | 7.35 s / 6.92 s / 33 MB |
| 1 agent, 500 ms model | 4.43 s / 3.07 s / 114 MB | 2.52 s / 17 ms / 16 MB |
| 50 processes, 500 ms model | 10.73 s / 140.03 s / 5707 MB | 2.56 s / 779 ms / 796 MB |

- With a model that takes 500 ms per call, one agent goes from 4.43 s to 2.52 s, nearly all of the latter the model wait.
- The 800-turn Blood samples vary widely (5.3 to 8.0 s).
- `6d2cb94` copies the conversation less. On a 4-core machine it takes 2.53 s / 2.20 s / 25 MB at 800 turns, where `0182c23`
  takes 5.59 s / 5.21 s / 33 MB (medians of 9 alternating runs).
- The same Python agent with an in-process model takes 9 s at 800 turns (below), so much of the 102 s is probably its HTTP model client.

**Python SDK over Blood (preview, where we lose)**

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS |
|---|---|---|
| SDK, 50 tool turns | 233 ms / 236 ms / 93 MB | 234 ms / 150 ms / 106 MB |
| SDK, 200 tool turns | 1.05 s / 1.05 s / 94 MB | 1.51 s / 938 ms / 111 MB |
| SDK, 800 tool turns | 8.89 s / 8.93 s / 96 MB | 12.88 s / 6.28 s / 131 MB |
| SDK, 200 tool turns in a thread | 1.15 s / 1.18 s / 98 MB | 2.38 s / 1.46 s / 139 MB |
| SDK, 1000 tool turns | 11.70 s / 11.75 s / 97 MB | 19.05 s / 8.85 s / 138 MB |
| SDK, 600 tool turns, values stream | 6.15 s / 6.18 s / 96 MB | 9.30 s / 4.60 s / 128 MB |

## Coverage and limits

`conformance/scoreboard.json` holds one status per upstream SDK unit test, run from upstream's unmodified tests
against the Blood binary: **4,055 pass, 196 fail**, 89 pass without reaching Blood (not counted), 10 are not
applicable and 1 is skipped. `conformance/run.py --summary` prints it per file. The other packages under `libs/` are
barely started.

- **Never tested with a real model.** Treat real provider behaviour as unverified.
- **The Python wheel is a preview.** `scripts/build_wheels.sh` builds a `deepagents` replacement that needs no code
  change, but it is **slower than upstream on long runs** and uses more memory. Speeding it up is the next job.
- **Blood is pre-alpha and its TLS stack is unaudited.** `EXECUTE=1` has no sandbox. Read
  [docs/SECURITY.md](docs/SECURITY.md).
- Module-by-module gaps are in [docs/COMPONENTS.md](docs/COMPONENTS.md) and [docs/PARITY.md](docs/PARITY.md).

## License

MIT, like upstream (Copyright LangChain, Inc.). Built with AI coding agents. Independent experiment, not affiliated
with or endorsed by LangChain.
