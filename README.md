# deepagents-blood

A port of LangChain's [deepagents](https://github.com/langchain-ai/deepagents) Python SDK to
[Blood](https://github.com/anomalyco/blood), pinned to upstream 0.7.58 (`a0d4e8c`) and Blood 0.0.28.

It starts in milliseconds and uses about 20 times less memory per agent. It does not make a model answer faster.

**Status: early.** The goal is the whole SDK, measured by upstream's own unit tests run against the Blood binary.
`conformance/run.py --summary` prints how many pass. Most do not yet.

Working today:

- `deepagents "do this task"`: one task from the shell, its answer on stdout, `--help`, `--version`, flags alongside
  environment variables, and one-line errors that say what to change (see [Run it](#run-it))
- `deepagents run`: the ported `create_deep_agent` with file tools, subagents, summarization, optional planning, memory,
  skills, MCP tools, async subagents and shell commands, human approval, and conversations that go on in a later process,
  against an OpenAI-compatible or an Anthropic model
- the filesystem, state, store, sandbox and local shell backends, permission rules, and the glob, grep, path and pagination code all backends share

Not ported yet:

- the hosted backends
- the rubric in `deepagents run`
- streaming to the caller
- context windows of models other than OpenAI's and Anthropic's

[docs/COMPONENTS.md](docs/COMPONENTS.md) has the full list.

## Install a release

The standalone binary needs no Blood compiler, Python or checkout. Releases are packaged as one tarball per platform with
`SHA256SUMS`; there is no GitHub release or hosted download yet, so the artifact is built or taken from CI's private
`platforms` artifacts.

| Platform | File | Needs |
|---|---|---|
| Linux x86-64 | `deepagents-VERSION-linux-x86_64.tar.gz` | glibc 2.38+ (Ubuntu 24.04 or newer), an x86-64-v3 CPU (AVX2) |
| Linux arm64 | `deepagents-VERSION-linux-arm64.tar.gz` | glibc 2.38+ |
| macOS, Apple Silicon | `deepagents-VERSION-macos-arm64.tar.gz` | macOS 15 or newer; ad-hoc signed, not notarized |

Build the tarball for this machine and install it from the local artifact directory:

```sh
scripts/build_release.sh --out dist            # needs scripts/setup.sh once
sh install.sh --release-dir dist               # verifies SHA256SUMS; installs to ~/.local/bin/deepagents
export PATH="$HOME/.local/bin:$PATH"
deepagents run
```

`--prefix DIR` changes where it installs (`DIR/bin/deepagents`). From a private URL or artifact server,
`sh install.sh --release-url https://host/path --version VER`. A tarball whose checksum does not match is refused before
anything is installed. The clean-container test installs and runs the tarball in a bare `ubuntu:24.04` Docker image:

```sh
python3 conformance/test_install.py --dist dist        # Docker, on Linux
python3 conformance/test_install.py --dist dist --local # this machine, also for macOS
```

## Run it

```sh
scripts/setup.sh                                   # Blood, Clang, uv, and FFmpeg headers for video; once
blood build
python3 conformance/fake_model/server.py &         # a scripted model on port 8765; no key, no cost
./deepagents --help
./deepagents --version                             # deepagents 0.7.58
mkdir -p /tmp/work
./deepagents --dir /tmp/work "do the task"         # prints the answer: finished
./deepagents --dir /tmp/work -m gpt-4.1-mini --system-prompt "Be brief." "write a note"
ROOT=/tmp/work PROMPT="do the task" ./deepagents run   # the scripted RESULT protocol, unchanged
```

`deepagents "task"` is the everyday command:

- `deepagents --help` lists every option with the environment variable it overrides; `--version` (or `-V`) prints
  `deepagents 0.7.58`.
- A flag beats the environment: `--model`/`-m` (`MODEL`), `--dir`/`-C` (`ROOT`), `--url`, `--api-key`,
  `--system-prompt` (`SYSTEM_PROMPT`, new), `--memory` (`MEMORY`), `--skills` (`SKILLS`), `--todos`, `--execute`,
  `--events`, `--stream`, `--checkpoints`, `--thread-id`, `--config`, `--mcp`, `--tools`, `--rubric`,
  `--async-subagents`, `--context-window` and `--thread`. Without the flag the variable below applies.
- The answer is printed as plain text on stdout. `--events` prints the run's JSON event lines first, as `run` does.
- `deepagents --thread` reads `{"say": ...}` steps from stdin and answers `{"answer": ...}` lines: the same protocol
  as `THREAD=1` of `run`. A turn that waits for approval is answered with `{"resume": ...}`.
- `run`, `rpc`, `help` and `version` are reserved subcommands; write `deepagents -- run` for a task spelled that way.
- A failure prints one sentence saying what to change (`cannot reach the model at ... Check --url or URL`), never an
  error class or a stack trace. Bad options print what was wrong and `Try deepagents --help for usage.`, exit 2.
- `deepagents run` (environment configured, `RESULT ...` line on stdout) and `deepagents rpc` behave as before;
  flags also work with `run`.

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

`scripts/check.sh` runs every check that CI runs. None of them calls a real model.

## Benchmarks

Both sides run the same scripted conversation against the same local server. Medians, on 4 cores. The table was measured before
`deepagents run` moved to the ported runtime, which takes about 1.4 MB and 4 ms of CPU more per agent:

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS |
|---|---|---|
| 1 agent, 5 model calls | 1.41 s / 1.63 s / 114.1 MB | 12.5 ms / 11.3 ms / 11.4 MB |
| 10 processes | 4.09 s / 16.17 s / 1141.0 MB | 30.6 ms / 77.3 ms / 113.6 MB |
| 50 processes | 21.97 s / 87.11 s / 5704.5 MB | 140 ms / 341 ms / 567.4 MB |
| 50 subagents in 1 process | 2.61 s / 2.88 s / 118.7 MB | 53.8 ms / 113 ms / 25.3 MB |
| 1 agent, 50 tool turns | 2.00 s / 2.20 s / 114.8 MB | 86.9 ms / 71.9 ms / 12.1 MB |
| 1 agent, 200 tool turns | 7.87 s / 7.99 s / 116.9 MB | 408 ms / 341 ms / 14.6 MB |
| 1 agent, 800 tool turns | 84.33 s / 84.09 s / 121.0 MB | 3.54 s / 3.26 s / 26.3 MB |
| 1 agent, each model call takes 500 ms | 3.94 s / 1.66 s / 114.1 MB | 2.52 s / 15.4 ms / 11.4 MB |
| 50 processes, each model call takes 500 ms | 22.10 s / 84.45 s / 5704.5 MB | 2.57 s / 631 ms / 566.6 MB |
| Python SDK over Blood, 50 tool turns | 192 ms / 194 ms / 93.0 MB | 210 ms / 130 ms / 102.2 MB |
| Python SDK over Blood, 200 tool turns | 872 ms / 879 ms / 93.8 MB | 1.65 s / 1.18 s / 108.8 MB |
| Python SDK over Blood, 800 tool turns | 6.07 s / 6.10 s / 96.5 MB | 15.42 s / 10.43 s / 134.0 MB |
| Python SDK over Blood, 200 tool turns with a checkpointer | 1.38 s / 1.40 s / 96.7 MB | 2.35 s / 1.63 s / 136.9 MB |

How to read this:

- **It compares two implementations, not two languages.** Most of Python's time is importing LangChain and LangGraph.
  The Blood port also does less today, because most of the SDK is missing.
- **With a real model the gap in wall time shrinks.** At 500 ms per call, one agent goes from 4.0 s to 2.5 s, and 2.5 s
  of that is the model. Longer calls shrink it further. What stays is startup, memory and running many agents at once.
- **The last four rows are not the binary alone.** There the Python SDK in `conformance/shim` drives Blood over a pipe,
  with a model in the same process, and only `invoke` is timed. Long runs are slower than upstream that way.
- Most of Blood's peak RSS is code: pages of the binary and of glibc, which processes share. With 50 processes, one costs
  about 1.3 MB of its own.
- Peak RSS for several processes is the sum of each process's peak, so shared pages count more than once.

Run them with `conformance/setup.sh && bench/run.py`. Raw samples are in [bench/results](bench/results).

## Contributing

Read [AGENTS.md](AGENTS.md). Work reaches `main` through a merge queue, and the conformance score only goes up.

MIT, like upstream.
