# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at f7489a361b9a. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for the model reply); teardown is the rest until every agent process exits; total is startup plus work plus teardown.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.56 s / 8 ms | 63 ms / 7 ms | 469 ms / 4 ms | 2.09 s / 19 ms | 2.05 s / 17 ms | 126.3 MB / 12.2 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.56 s / 6 ms | 116 ms / 18 ms | 419 ms / 4 ms | 2.11 s / 29 ms | 2.09 s / 27 ms | 126.4 MB / 12.3 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,419 | 1.57 s / 8 ms | 140 ms / 25 ms | 468 ms / 4 ms | 2.14 s / 37 ms | 2.10 s / 31 ms | 126.3 MB / 12.1 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.60 s / 9 ms | 63 ms / 8 ms | 471 ms / 3 ms | 2.14 s / 20 ms | 2.13 s / 16 ms | 126.2 MB / 11.9 MB |
| large_tool_output | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,514 / 13,514 | 1.60 s / 10 ms | 93 ms / 35 ms | 469 ms / 4 ms | 2.16 s / 49 ms | 2.14 s / 58 ms | 126.8 MB / 12.6 MB |
| shell_and_timeout | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,804 / 12,804 | 1.56 s / 10 ms | 2.08 s / 2.01 s | 471 ms / 4 ms | 4.11 s / 2.02 s | 2.09 s / 32 ms | 126.1 MB / 12.4 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,388 | 1.57 s / 9 ms | 70 ms / 15 ms | 418 ms / 4 ms | 2.05 s / 28 ms | 2.04 s / 24 ms | 126.3 MB / 12.7 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,322 | 1.56 s / 9 ms | 1.15 s / 1.01 s | 422 ms / 5 ms | 3.16 s / 1.03 s | 2.14 s / 28 ms | 126.9 MB / 13.8 MB |
| mcp_tool_call | pass 5/5 | pass 5/5 | 2 / 2 | 3 / 3 | 8,921 / 8,921 | 2.45 s / 39 ms | 46 ms / 7 ms | 719 ms / 10 ms | 3.21 s / 56 ms | 3.18 s / 54 ms | 171.0 MB / 11.9 MB |
| skills | pass 5/5 | pass 5/5 | 3 / 3 | 3 / 3 | 10,492 / 10,492 | 1.56 s / 9 ms | 61 ms / 6 ms | 469 ms / 4 ms | 2.05 s / 19 ms | 2.04 s / 16 ms | 126.4 MB / 12.5 MB |
| memory | pass 5/5 | pass 5/5 | 1 / 1 | 2 / 2 | 8,379 / 8,379 | 1.57 s / 9 ms | 38 ms / 4 ms | 419 ms / 4 ms | 2.03 s / 18 ms | 2.01 s / 15 ms | 126.0 MB / 12.1 MB |
| summarization | pass 5/5 | pass 5/5 | 8 / 8 | 10 / 10 | 88,191 / 88,191 | 1.59 s / 6 ms | 118 ms / 28 ms | 468 ms / 4 ms | 2.18 s / 37 ms | 2.15 s / 29 ms | 127.1 MB / 13.5 MB |
| human_approval | pass 5/5 | pass 5/5 | 2 / 2 | 2 / 2 | 5,673 / 5,673 | 1.59 s / 9 ms | 39 ms / 5 ms | 418 ms / 4 ms | 2.04 s / 18 ms | 2.02 s / 15 ms | 126.4 MB / 12.1 MB |
| checkpoint_resume | pass 5/5 | pass 5/5 | 4 / 4 | 5 / 5 | 14,877 / 14,877 | 3.12 s / 30 ms | 162 ms / 40 ms | 424 ms / 12 ms | 3.71 s / 82 ms | 2.01 s / 30 ms | 127.9 MB / 15.0 MB |
| interrupted_run | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,751 / 12,751 | 3.18 s / 39 ms | 627 ms / 123 ms | 424 ms / 12 ms | 4.28 s / 175 ms | 4.12 s / 53 ms | 128.1 MB / 14.8 MB |
| multi_turn | pass 5/5 | pass 5/5 | 2 / 2 | 5 / 5 | 14,285 / 14,285 | 1.54 s / 9 ms | 101 ms / 12 ms | 420 ms / 4 ms | 2.10 s / 26 ms | 2.07 s / 20 ms | 126.5 MB / 12.0 MB |

## What is missing

Nothing is blocked.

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
- **mcp_tool_call:** nowhere; every request to the model is the same
- **skills:** nowhere; every request to the model is the same
- **memory:** nowhere; every request to the model is the same
- **summarization:** nowhere; every request to the model is the same
- **human_approval:** nowhere; every request to the model is the same
- **checkpoint_resume:** nowhere; every request to the model is the same
- **interrupted_run:** nowhere; every request to the model is the same
- **multi_turn:** nowhere; every request to the model is the same
