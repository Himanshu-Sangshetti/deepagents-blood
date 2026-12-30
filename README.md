# deepagents-blood

A port of LangChain's [deepagents](https://github.com/langchain-ai/deepagents) Python SDK to
[Blood](https://github.com/anomalyco/blood), pinned to upstream 0.7.58 (`a0d4e8c`) and Blood 0.0.28.

It starts in milliseconds and uses about 40 times less memory per agent. It does not make a model answer faster.

**Status: early.** The goal is the whole SDK, measured by upstream's own unit tests run against the Blood binary.
`conformance/run.py --summary` prints how many pass. Most do not yet.

Working today:

- an agent loop with file tools, planning and parallel subagents, over an OpenAI-compatible model
- the shared backend code: glob, grep over stored files, paths, file content and pagination

Not ported yet:

- the backend classes, permissions, and moving large results out of the conversation
- skills, memory, summarization, async subagents and the rubric
- checkpoints and resume, human approval, and streaming to the caller
- the Anthropic adapter, model profiles, and real API keys, retries and timeouts for the OpenAI one

[docs/COMPONENTS.md](docs/COMPONENTS.md) has the full list.

## Run it

```sh
scripts/setup.sh                                   # Blood, Clang and uv; once
blood build
python3 conformance/fake_model/server.py &         # a scripted model on port 8765; no key, no cost
mkdir -p /tmp/work
ROOT=/tmp/work PROMPT="do the task" ./deepagents run
```

`scripts/check.sh` runs every check that CI runs. None of them calls a real model.

## Benchmarks

Both sides run the same scripted conversation against the same local server. Medians, on 4 cores:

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
