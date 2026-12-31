# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at b3e9822254e5. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for the model reply); teardown is the rest until every agent process exits; total is startup plus work plus teardown.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.58 s / 8 ms | 72 ms / 6 ms | 421 ms / 4 ms | 2.09 s / 18 ms | 2.08 s / 16 ms | 126.3 MB / 11.8 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.59 s / 9 ms | 108 ms / 24 ms | 420 ms / 4 ms | 2.11 s / 38 ms | 2.07 s / 34 ms | 126.4 MB / 11.9 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,419 | 1.66 s / 9 ms | 109 ms / 30 ms | 469 ms / 4 ms | 2.27 s / 43 ms | 2.22 s / 37 ms | 126.3 MB / 11.9 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.64 s / 6 ms | 57 ms / 6 ms | 418 ms / 3 ms | 2.09 s / 15 ms | 2.07 s / 12 ms | 126.3 MB / 11.8 MB |
| large_tool_output | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,514 / 13,514 | 1.61 s / 8 ms | 97 ms / 37 ms | 422 ms / 4 ms | 2.12 s / 48 ms | 2.11 s / 58 ms | 126.8 MB / 12.8 MB |
| shell_and_timeout | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,804 / 12,804 | 1.53 s / 9 ms | 2.07 s / 2.01 s | 420 ms / 4 ms | 4.03 s / 2.03 s | 2.03 s / 35 ms | 126.0 MB / 12.0 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,388 | 1.55 s / 9 ms | 79 ms / 10 ms | 469 ms / 3 ms | 2.07 s / 24 ms | 2.06 s / 19 ms | 126.3 MB / 12.5 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,322 | 1.55 s / 9 ms | 1.16 s / 1.02 s | 521 ms / 5 ms | 3.23 s / 1.03 s | 2.19 s / 30 ms | 127.0 MB / 13.7 MB |
| mcp_tool_call | pass 5/5 | pass 5/5 | 2 / 2 | 3 / 3 | 8,921 / 8,921 | 2.45 s / 38 ms | 46 ms / 7 ms | 668 ms / 9 ms | 3.17 s / 52 ms | 3.15 s / 50 ms | 171.0 MB / 11.8 MB |
| skills | pass 5/5 | pass 5/5 | 3 / 3 | 3 / 3 | 10,492 / 10,492 | 1.57 s / 9 ms | 76 ms / 6 ms | 471 ms / 4 ms | 2.11 s / 19 ms | 2.09 s / 17 ms | 126.3 MB / 12.0 MB |
| memory | pass 5/5 | pass 5/5 | 1 / 1 | 2 / 2 | 8,379 / 8,379 | 1.54 s / 8 ms | 38 ms / 4 ms | 419 ms / 4 ms | 1.97 s / 15 ms | 1.95 s / 13 ms | 126.0 MB / 11.7 MB |
| summarization | pass 5/5 | pass 5/5 | 8 / 8 | 10 / 10 | 88,191 / 88,191 | 1.55 s / 9 ms | 121 ms / 39 ms | 469 ms / 5 ms | 2.08 s / 54 ms | 2.07 s / 41 ms | 127.1 MB / 13.1 MB |
| human_approval | pass 5/5 | pass 5/5 | 2 / 2 | 2 / 2 | 5,673 / 5,673 | 1.57 s / 6 ms | 39 ms / 4 ms | 419 ms / 4 ms | 2.03 s / 14 ms | 1.98 s / 11 ms | 126.4 MB / 11.7 MB |
| checkpoint_resume | pass 5/5 | pass 5/5 | 4 / 4 | 5 / 5 | 14,877 / 14,877 | 3.11 s / 33 ms | 156 ms / 38 ms | 375 ms / 12 ms | 3.68 s / 80 ms | 1.98 s / 27 ms | 128.1 MB / 14.5 MB |
| interrupted_run | pass 5/5 | **FAIL** 3/5: no process left behind | 3 / 3 | 4 / 4 | 12,751 / 12,751 | 3.02 s / 33 ms | 600 ms / 36 ms | 370 ms / 12 ms | 3.94 s / 81 ms | 3.82 s / 43 ms | 128.0 MB / 14.4 MB |
| multi_turn | pass 5/5 | pass 5/5 | 2 / 2 | 5 / 5 | 14,285 / 14,285 | 1.50 s / 8 ms | 66 ms / 10 ms | 418 ms / 4 ms | 1.98 s / 22 ms | 1.94 s / 16 ms | 126.4 MB / 11.7 MB |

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
