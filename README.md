![Deep Agents, rebuilt in Blood](docs/assets/banner.png)

<p align="center">
  <a href="#use-it"><strong>Use it</strong></a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="docs/COMPATIBILITY.md">Compatibility</a> ·
  <a href="docs/BENCHMARKS.md">Every number</a>
</p>

I'm still building and optimizing this, so expect some rough edges.

I rewrote LangChain's [Deep Agents SDK](https://github.com/langchain-ai/deepagents) in [Blood](https://blood-lang.org).
You can keep writing the same Python and have the agent run in Blood underneath, or run the whole agent as one binary
with no Python at all.

## Use it

It is the same `deepagents` package, with the same import and the same code. Your models and tools stay in Python.

```python
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langgraph.checkpoint.memory import InMemorySaver


def get_weather(city: str) -> str:
    """Get the weather for a city."""
    return f"It's sunny in {city}."


agent = create_deep_agent(
    model="openai:gpt-4.1-mini",
    tools=[get_weather],
    system_prompt="You are a research assistant.",
    subagents=[{"name": "researcher", "description": "Looks things up.", "system_prompt": "Research the question."}],
    backend=FilesystemBackend(root_dir=".", virtual_mode=True),
    checkpointer=InMemorySaver(),
)

config = {"configurable": {"thread_id": "1"}}
message = {"role": "user", "content": "Research LangGraph and write notes to /notes.md"}
for chunk in agent.stream({"messages": [message]}, config, stream_mode="updates"):
    print(chunk)
```

To install it, build the wheel once. This works on Linux and Apple Silicon Macs, with Python 3.11 or newer.

```sh
git clone https://github.com/Himanshu-Sangshetti/deepagents-blood && cd deepagents-blood
scripts/setup.sh
export PATH="$HOME/.blood/bin:$PATH"
blood build --release
python3 scripts/build_wheel.py
python3 -m venv venv && . venv/bin/activate
pip install dist/*.whl langchain-openai
```

### Or as one binary

The same build gives you `./deepagents`. Point it at any OpenAI-compatible endpoint.

```sh
export API_KEY=your-key
./deepagents --url https://api.openai.com/v1/chat/completions -m gpt-4.1-mini "summarise the files here"
```

`./deepagents --help` shows the rest: threads, streaming events, memory, skills, MCP servers and permissions.

## Benchmarks

**No real model is used in these.** The agents and their tools are real, but the LLM is a stand-in that plays back the
same script to both sides: a local server for the binary, and a model inside the process for the Python package. So these measure what the agent itself costs, not how well it does a task.

With a real model, most of your waiting is for the model. If a call takes 2 s, 200 turns are about 400 s of model time,
and the binary saves about 10 s of that. Where it really helps is starting up and running many agents on one machine.

### As one binary

The binary has no Python in it, so these don't include Python tools of your own. One short task is mostly Python's
startup. In the long runs, most of Python's time goes into the OpenAI client preparing the whole history for every call.

![One task: Blood 13 ms, Python 2.24 s. 50 agents: 797 MB against 5.6 GB. 200 tool turns: 318 ms against 9.84 s.](docs/assets/standalone.png)

![A replay of the 200 tool turn run. Blood finishes in 318 ms, Python in 9.84 s.](docs/assets/race.gif)

| | Python | Blood | |
|---|---:|---:|---|
| One task, start to exit | 2.24 s | 13 ms | **166x faster** |
| 50 tool turns | 2.51 s | 73 ms | **35x faster** |
| 200 tool turns | 9.84 s | 318 ms | **31x faster** |
| 800 tool turns | 123.50 s | 2.82 s | **44x faster** |
| 50 subagents in one process | 3.07 s | 76 ms | **41x faster** |
| 50 agents at once | 8.66 s | 153 ms | **56x faster** |
| Memory for those 50 | 5.6 GB | 797 MB | **7.2x less** |
| 50 agents, model takes 500 ms | 10.86 s | 2.56 s | **4.2x faster** |

### Inside your Python code

This is the like-for-like comparison: the same Python code, with the model and tools still in Python. The gain is much
smaller.

![agent.invoke() time. 50 tool turns: Blood 208 ms, Python 296 ms. 200: 1.04 s against 1.61 s. 800: 7.16 s against 11.03 s.](docs/assets/package.png)

It costs more memory, 105 to 139 MB against 93 to 98 MB, because Python and Blood are both running. A 200 turn run on a
saved thread is also still slower, 1.76 s against 1.57 s. I'm working on both.

<sub>Medians on a 16 vCPU cloud machine, upstream 0.7.58 with Python 3.12. [All the numbers, and how to run them](docs/BENCHMARKS.md).</sub>

## Does it behave the same?

I run upstream's own unit tests against it on Linux. **4,119 of 4,351 pass.** 105 fail, 116 pass without really exercising the
Blood code so I don't count them, and 11 don't apply or are skipped. I also run the same agent apps on both packages and
compare what comes out, including saved threads that move from one to the other and back.
[What differs is written down here](docs/COMPATIBILITY.md).

Blood itself is pre-alpha and the shell tool has no sandbox, so read the [security notes](docs/SECURITY.md) before you
point it at anything important.

This is a personal project, built with AI coding agents. It is not an official LangChain project. MIT licensed, the same
as upstream.
