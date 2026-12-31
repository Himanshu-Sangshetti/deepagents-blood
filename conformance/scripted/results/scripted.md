# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at 5f5ce2787e55. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for the model reply); teardown is the rest until every agent process exits; total is startup plus work plus teardown.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.56 s / 8 ms | 62 ms / 6 ms | 418 ms / 3 ms | 2.04 s / 18 ms | 2.02 s / 15 ms | 126.4 MB / 8.0 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.53 s / 7 ms | 103 ms / 20 ms | 371 ms / 3 ms | 2.04 s / 29 ms | 2.01 s / 25 ms | 126.5 MB / 7.9 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,419 | 1.53 s / 8 ms | 116 ms / 27 ms | 417 ms / 4 ms | 2.06 s / 39 ms | 2.03 s / 33 ms | 126.4 MB / 7.8 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.51 s / 7 ms | 50 ms / 8 ms | 367 ms / 3 ms | 1.93 s / 19 ms | 1.91 s / 15 ms | 126.3 MB / 7.8 MB |
| large_tool_output | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,514 / 13,514 | 1.51 s / 8 ms | 88 ms / 36 ms | 368 ms / 4 ms | 1.99 s / 48 ms | 1.97 s / 59 ms | 126.9 MB / 8.4 MB |
| shell_and_timeout | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,804 / 12,804 | 1.52 s / 8 ms | 2.07 s / 2.01 s | 471 ms / 4 ms | 4.11 s / 2.02 s | 2.10 s / 33 ms | 126.1 MB / 7.7 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,388 | 1.54 s / 7 ms | 71 ms / 12 ms | 418 ms / 3 ms | 2.07 s / 24 ms | 2.04 s / 20 ms | 126.3 MB / 8.2 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,322 | 1.68 s / 8 ms | 1.15 s / 1.01 s | 422 ms / 4 ms | 3.25 s / 1.02 s | 2.21 s / 24 ms | 126.9 MB / 9.3 MB |
| mcp_tool_call | pass 5/5 | blocked: MCP tools | 2 / 2 | 3 / 3 | 8,921 / 8,582 | 2.52 s / 6 ms | 47 ms / 4 ms | 718 ms / 2 ms | 3.34 s / 13 ms | 3.31 s / 11 ms | 171.0 MB / 7.6 MB |
| skills | pass 5/5 | pass 5/5 | 3 / 3 | 3 / 3 | 10,492 / 10,492 | 1.61 s / 9 ms | 71 ms / 7 ms | 471 ms / 4 ms | 2.16 s / 19 ms | 2.13 s / 15 ms | 126.4 MB / 7.9 MB |
| memory | pass 5/5 | pass 5/5 | 1 / 1 | 2 / 2 | 8,379 / 8,379 | 1.63 s / 9 ms | 41 ms / 4 ms | 519 ms / 3 ms | 2.19 s / 16 ms | 2.18 s / 14 ms | 126.2 MB / 7.8 MB |
| summarization | pass 5/5 | pass 5/5 | 8 / 8 | 10 / 10 | 88,191 / 88,191 | 1.53 s / 6 ms | 118 ms / 31 ms | 420 ms / 3 ms | 2.09 s / 40 ms | 2.06 s / 32 ms | 127.1 MB / 9.0 MB |
| human_approval | pass 5/5 | blocked: approval interrupts | 2 / 2 | 2 / 2 | 5,673 / 5,638 | 1.56 s / 7 ms | 39 ms / 4 ms | 418 ms / 3 ms | 2.02 s / 15 ms | 1.99 s / 13 ms | 126.4 MB / 7.7 MB |
| checkpoint_resume | pass 5/5 | blocked: durable checkpoints | 4 / 2 | 5 / 2 | 14,877 / 5,701 | 3.19 s / 8 ms | 153 ms / 4 ms | 475 ms / 12 ms | 3.81 s / 25 ms | 2.10 s / 5 ms | 128.0 MB / 2.0 MB |
| interrupted_run | pass 5/5 | blocked: durable checkpoints | 3 / 3 | 4 / 4 | 12,751 / 12,335 | 3.14 s / 16 ms | 686 ms / 25 ms | 472 ms / 4 ms | 4.28 s / 46 ms | 4.12 s / 31 ms | 128.1 MB / 7.6 MB |
| multi_turn | pass 5/5 | pass 5/5 | 2 / 2 | 5 / 5 | 14,285 / 14,285 | 1.54 s / 9 ms | 70 ms / 11 ms | 418 ms / 4 ms | 2.09 s / 24 ms | 2.04 s / 17 ms | 126.5 MB / 7.8 MB |

## What is missing

| missing capability | tasks that need it | unblocked by it alone |
|---|---|---|
| durable checkpoints | 2: checkpoint_resume, interrupted_run | checkpoint_resume, interrupted_run |
| MCP tools | 1: mcp_tool_call | mcp_tool_call |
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
- **skills:** nowhere; every request to the model is the same
- **memory:** nowhere; every request to the model is the same
- **summarization:** nowhere; every request to the model is the same
- **human_approval:** request 2, messages[2].content: Python "User rejected the tool call for `delete` with id call_0_0_1. The tool was not executed. Do…", Blood "Deleted /old.log"
- **checkpoint_resume:** Python sends 3 more, from request 4
- **interrupted_run:** request 3, messages[0].content: Python "First write the word building to /state.txt. Then run the command `sh release.sh`, which t…", Blood "I stopped the release. Do not run it again. Write the word cancelled to /state.txt."
- **multi_turn:** nowhere; every request to the model is the same
