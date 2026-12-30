# deepagents-blood

A port of LangChain's [deepagents](https://github.com/langchain-ai/deepagents) Python SDK to
[Blood](https://github.com/anomalyco/blood), pinned to upstream `a0d4e8c` (0.7.58) and Blood 0.0.28.

**Status: early.** The goal is the whole SDK at behavioural parity with upstream's own test suite. Today it has:

- an agent loop with the default file and planning tools, over an OpenAI-compatible model, streaming or not
- the shared backend code: glob, grep, paths, file content and pagination

Everything else is not ported yet: the backend classes, subagents, skills, memory, summarization, permissions,
checkpointing, interrupts, the Anthropic adapter and the profiles.

## Run it

```sh
scripts/setup.sh          # Blood, Clang and uv; run once
blood build
python3 conformance/fake_model/server.py --help     # a scripted model to try it against
URL=http://127.0.0.1:8765/v1/chat/completions MODEL=... ROOT=/tmp/work PROMPT="Create hello.txt" ./deepagents run
```

## Check it

```sh
blood check && blood lint && blood test
python3 conformance/scripted/run.py     # same requests and results as recorded Python runs, on a fake model
```

No check calls a real model.

MIT, like upstream.
