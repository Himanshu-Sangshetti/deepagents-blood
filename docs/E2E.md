# End-to-end tasks

Real tasks that upstream Python deepagents and the standalone Blood binary both do, with the same model endpoint, prompt
and seed files. They order the work: what blocks the most tasks comes first. Upstream's unit tests stay as the drift
check.

The latest numbers are in [`results/scripted.md`](../conformance/scripted/results/scripted.md), made from the raw
results next to it.

## Tasks

Status on 2026-12-31. Python passes all 16. Blood passes 6, and 10 are blocked.

| task | taken from | Blood |
|---|---|---|
| `multi_file_edit` | evals, `test_file_operations.py` | pass |
| `search_then_edit` | evals, `test_file_operations.py` | pass |
| `recover_from_tool_error` | evals, `test_file_operations.py` | pass; `grep` lacks upstream's "literal text, not regex" hint |
| `long_file_paging` | evals, `test_file_operations.py` | pass |
| `one_subagent` | evals, `test_subagents.py` | pass; the subagent's name is not sent on its messages |
| `parallel_subagents` | `examples/deep_research` | pass; same difference |
| `large_tool_output` | integration, `test_filesystem_middleware.py` | blocked: shell, offloading large results |
| `shell_and_timeout` | `examples/deploy-coding-agent` | blocked: shell |
| `mcp_tool_call` | evals, `test_mcp_tool_search.py` | blocked: MCP tools |
| `skills` | evals, `test_skills.py` | blocked: skills |
| `memory` | evals, `test_memory.py` | blocked: memory |
| `summarization` | evals, `test_summarization.py` | blocked: summarization |
| `human_approval` | integration, `test_hitl.py` | blocked: approval, threads |
| `checkpoint_resume` | evals, `test_summarization.py`; `libs/code` | blocked: threads, durable checkpoints |
| `interrupted_run` | `backends/local_shell.py`; `examples/ralph_mode` | blocked: shell, threads, durable checkpoints |
| `multi_turn` | evals, `test_memory_multiturn.py` | blocked: threads |

`tasks.py` names the exact upstream test of each. Prompts are adapted so that the result is a file, and so can be checked
without judging words. Upstream has no real-model test for a killed or cancelled run, so the last two sources of
`checkpoint_resume` and `interrupted_run` are the code and example that do it.

## What to build next

**Conversation threads** hold back the most tasks: 4 of the 10. On their own they unblock only `multi_turn`. Shell
commands are next with 3, of which `shell_and_timeout` needs nothing else. Threads, shell and durable checkpoints
together unblock 4. MCP, skills, memory and summarization unblock one each and need nothing else.

`deepagents run` takes one prompt per process and has no setting for any of these, so each also needs a way in.

## Running them

```sh
conformance/scripted/run.py                        # the gate, on Blood only; scripts/check.sh runs it
conformance/scripted/run.py --compare --repeat 5   # head to head; rewrites results/scripted.{json,md}
conformance/scripted/run.py --compare try --task skills --repeat 1
```

`--compare` first builds both sides again in `.e2e/`: upstream from the pinned commit in its own venv, with the versions
from its lock files, and the Blood binary. Both agents get a PATH without Python. Every run has its own files, HOME,
checkpoints and model server. The only Python outside the upstream agent is the MCP server of `mcp_tool_call`, which is
started by absolute path.

A task passes on its outcome: files, processes left behind, calls that reached the MCP server, and what the model was
sent. Where the two sides' requests first differ is reported next to it. The gate fails when a recorded pass or a
recorded request match is lost, and when a check accepts one of the task's deliberately wrong results.

When a capability lands: delete its line from `MISSING` in `sides.py`, pass the setting in `Blood.start`, and run
`--compare --repeat 5`. A blocked task still runs in the comparison, so a stale label shows up there.

The report has separate startup, work and total columns. Startup is the sum over a run's agent processes of process
start to ready: for Python, until the agent is built and waits for a step; for Blood, until the process reaches the
model server. No model call is answered during startup. Work is the rest of the run, including tool work, request
handling and waiting for the model reply; total is startup plus work. In scripted mode the model is a local script, so
waiting for it is small. In live mode work and total include waiting for the real model.

Limits: the scripted model does not react to what a tool says, except that the outcome is then wrong. Token counts are
estimates. Finding processes left behind needs Linux.

## Live mode

```sh
E2E_LIVE_URL=https://api.example.com/v1 E2E_LIVE_KEY=... E2E_LIVE_MODEL=... \
E2E_LIVE_MAX_CALLS=300 E2E_LIVE_MAX_TOKENS=2000000 \
conformance/scripted/run.py --compare live --live --allow-spend --repeat 3
```

It has only been run against the local fake server. It costs money, so it needs the owner's approval.

- It refuses to start without `--allow-spend` and both caps. The caps cover the whole command. A request that could
  pass a cap is never sent; when a provider reports usage that passes a cap, the run stops at once and the report says
  where. One response can still overshoot the cap by its own reported usage, since usage is known only after the reply.
- Agents talk to a local proxy that holds the key. Agent processes are placed in their own user and PID namespace with
  their own `/proc`, so no agent-run command can read the runner's environment, `/proc`, files or arguments. If that
  isolation is unavailable, live mode refuses tasks that run shell commands instead of running them exposed. As a
  second line of defence, the key is redacted from the results file and report.
- Blocked tasks do not run on Blood, to save calls.
- The shell tasks run commands on this machine inside the agent's namespace, with no general sandbox. Use a disposable
  one anyway.
- A provider that wants `max_tokens` instead of `max_completion_tokens` needs `E2E_LIVE_OUTPUT_FIELD=max_tokens`.
