# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at 09480196d832. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for the model reply); teardown is the rest until every agent process exits; total is startup plus work plus teardown.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.54 s / 8 ms | 64 ms / 6 ms | 420 ms / 4 ms | 2.05 s / 18 ms | 2.03 s / 16 ms | 126.3 MB / 7.5 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.61 s / 9 ms | 114 ms / 22 ms | 420 ms / 3 ms | 2.14 s / 32 ms | 2.10 s / 30 ms | 126.4 MB / 7.5 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,419 | 1.60 s / 6 ms | 96 ms / 18 ms | 518 ms / 3 ms | 2.21 s / 26 ms | 2.18 s / 21 ms | 126.3 MB / 7.4 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.60 s / 6 ms | 59 ms / 7 ms | 469 ms / 3 ms | 2.16 s / 16 ms | 2.13 s / 13 ms | 126.3 MB / 7.4 MB |
| large_tool_output | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,514 / 13,514 | 1.55 s / 7 ms | 89 ms / 29 ms | 469 ms / 4 ms | 2.07 s / 39 ms | 2.06 s / 43 ms | 126.9 MB / 8.0 MB |
| shell_and_timeout | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,804 / 12,804 | 1.61 s / 6 ms | 2.07 s / 2.01 s | 421 ms / 4 ms | 4.15 s / 2.02 s | 2.15 s / 33 ms | 126.1 MB / 7.4 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,388 | 1.55 s / 6 ms | 71 ms / 13 ms | 420 ms / 3 ms | 2.04 s / 21 ms | 2.02 s / 19 ms | 126.4 MB / 7.9 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,322 | 1.54 s / 5 ms | 1.15 s / 1.01 s | 420 ms / 4 ms | 3.10 s / 1.02 s | 2.11 s / 23 ms | 127.0 MB / 9.0 MB |
| mcp_tool_call | pass 5/5 | blocked: MCP tools | 2 / 2 | 3 / 3 | 8,921 / 8,582 | 2.40 s / 7 ms | 41 ms / 5 ms | 567 ms / 2 ms | 2.96 s / 13 ms | 2.88 s / 11 ms | 171.0 MB / 7.2 MB |
| skills | pass 5/5 | blocked: skills | 3 / 3 | 3 / 3 | 10,492 / 8,830 | 1.51 s / 6 ms | 67 ms / 5 ms | 369 ms / 3 ms | 1.92 s / 15 ms | 1.89 s / 13 ms | 126.4 MB / 7.4 MB |
| memory | pass 5/5 | pass 5/5 | 1 / 1 | 2 / 2 | 8,379 / 8,379 | 1.53 s / 8 ms | 38 ms / 4 ms | 368 ms / 3 ms | 1.96 s / 14 ms | 1.93 s / 12 ms | 126.1 MB / 7.3 MB |
| summarization | pass 5/5 | pass 5/5 | 8 / 8 | 10 / 10 | 88,191 / 88,191 | 1.50 s / 8 ms | 108 ms / 35 ms | 368 ms / 4 ms | 1.94 s / 47 ms | 1.89 s / 36 ms | 127.1 MB / 8.7 MB |
| human_approval | pass 5/5 | blocked: approval interrupts | 2 / 2 | 2 / 2 | 5,673 / 5,638 | 1.50 s / 6 ms | 38 ms / 3 ms | 368 ms / 3 ms | 1.92 s / 12 ms | 1.90 s / 11 ms | 126.4 MB / 7.3 MB |
| checkpoint_resume | pass 5/5 | blocked: durable checkpoints | 4 / 2 | 5 / 2 | 14,877 / 5,701 | 3.05 s / 8 ms | 166 ms / 4 ms | 373 ms / 12 ms | 3.63 s / 24 ms | 2.00 s / 5 ms | 128.0 MB / 2.0 MB |
| interrupted_run | pass 5/5 | blocked: durable checkpoints | 3 / 3 | 4 / 4 | 12,751 / 12,335 | 3.14 s / 14 ms | 583 ms / 23 ms | 422 ms / 4 ms | 4.14 s / 40 ms | 3.98 s / 28 ms | 128.1 MB / 7.2 MB |
| multi_turn | pass 5/5 | pass 5/5 | 2 / 2 | 5 / 5 | 14,285 / 14,285 | 1.51 s / 6 ms | 69 ms / 9 ms | 417 ms / 4 ms | 1.97 s / 19 ms | 1.96 s / 14 ms | 126.5 MB / 7.3 MB |

## What is missing

| missing capability | tasks that need it | unblocked by it alone |
|---|---|---|
| durable checkpoints | 2: checkpoint_resume, interrupted_run | checkpoint_resume, interrupted_run |
| MCP tools | 1: mcp_tool_call | mcp_tool_call |
| skills | 1: skills | skills |
| approval interrupts | 1: human_approval | human_approval |

## First point where the two diverge

Every request body is compared as JSON, in order. Random session ids and times are masked first.

- **multi_file_edit:** nowhere; every request to the model is the same
- **search_then_edit:** nowhere; every request to the model is the same
- **recover_from_tool_error:** nowhere; every request to the model is the same
- **long_file_paging:** nowhere; every request to the model is the same
- **large_tool_output:** nowhere; every request to the model is the same
- **shell_and_timeout:** nowhere; every request to the model is the same
- **one_subagent:** nowhere; every request to the model is the same
- **parallel_subagents:** nowhere; every request to the model is the same
- **mcp_tool_call:** request 1, tools[8]: Python "{\"function\": {\"description\": \"Get a Sentry issue by its ID.\", \"name\": \"sentry_get_issue\", …", Blood nothing
- **skills:** request 1, messages[0].content: Python "[{\"text\": \"## Skills System\\n\\nYou have access to a skills library that provides specializ…", Blood "What ports do the frontend and the backend deploys use? Write them to /ports.txt as one li…"
- **memory:** nowhere; every request to the model is the same
- **summarization:** nowhere; every request to the model is the same
- **human_approval:** request 2, messages[2].content: Python "User rejected the tool call for `delete` with id call_0_0_1. The tool was not executed. Do…", Blood "Deleted /old.log"
- **checkpoint_resume:** Python sends 3 more, from request 4
- **interrupted_run:** request 3, messages[0].content: Python "First write the word building to /state.txt. Then run the command `sh release.sh`, which t…", Blood "I stopped the release. Do not run it again. Write the word cancelled to /state.txt."
- **multi_turn:** nowhere; every request to the model is the same
