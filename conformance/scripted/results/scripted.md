# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at 25f434d4239e. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run up to the last model reply (tools, request handling and waiting for the model reply); teardown is the rest until every agent process exits; total is startup plus work plus teardown.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | teardown | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.56 s / 5 ms | 112 ms / 5 ms | 513 ms / 3 ms | 2.21 s / 13 ms | 2.09 s / 11 ms | 126.5 MB / 5.8 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.61 s / 7 ms | 241 ms / 19 ms | 514 ms / 3 ms | 2.30 s / 29 ms | 2.10 s / 24 ms | 126.6 MB / 6.9 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,419 | 1.56 s / 4 ms | 348 ms / 17 ms | 513 ms / 2 ms | 2.42 s / 23 ms | 2.14 s / 18 ms | 126.5 MB / 6.9 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.58 s / 6 ms | 148 ms / 8 ms | 563 ms / 3 ms | 2.28 s / 16 ms | 2.10 s / 12 ms | 126.4 MB / 5.7 MB |
| large_tool_output | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,514 / 13,514 | 1.60 s / 7 ms | 167 ms / 31 ms | 512 ms / 3 ms | 2.27 s / 41 ms | 2.11 s / 45 ms | 127.0 MB / 6.8 MB |
| shell_and_timeout | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 12,804 / 12,804 | 1.57 s / 5 ms | 2.11 s / 2.01 s | 562 ms / 3 ms | 4.22 s / 2.02 s | 2.12 s / 27 ms | 126.2 MB / 5.7 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,388 | 1.58 s / 7 ms | 213 ms / 10 ms | 462 ms / 2 ms | 2.30 s / 19 ms | 2.09 s / 15 ms | 126.5 MB / 6.1 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,322 | 1.53 s / 6 ms | 1.22 s / 1.01 s | 511 ms / 3 ms | 3.25 s / 1.02 s | 2.15 s / 18 ms | 127.1 MB / 6.5 MB |
| mcp_tool_call | pass 5/5 | blocked: MCP tools | 2 / 2 | 3 / 3 | 8,921 / 8,582 | 2.45 s / 5 ms | 90 ms / 4 ms | 709 ms / 2 ms | 3.25 s / 12 ms | 3.14 s / 9 ms | 171.3 MB / 5.5 MB |
| skills | pass 5/5 | blocked: skills | 3 / 3 | 3 / 3 | 10,492 / 8,830 | 1.59 s / 5 ms | 102 ms / 6 ms | 512 ms / 3 ms | 2.22 s / 14 ms | 2.10 s / 11 ms | 126.5 MB / 5.7 MB |
| memory | pass 5/5 | blocked: memory | 1 / 1 | 2 / 2 | 8,379 / 5,577 | 1.60 s / 6 ms | 38 ms / 3 ms | 462 ms / 3 ms | 2.07 s / 11 ms | 2.00 s / 9 ms | 126.4 MB / 5.6 MB |
| summarization | pass 5/5 | blocked: summarization | 8 / 8 | 10 / 9 | 88,191 / 121,706 | 1.60 s / 4 ms | 505 ms / 19 ms | 511 ms / 2 ms | 2.60 s / 24 ms | 2.18 s / 14 ms | 127.2 MB / 6.7 MB |
| human_approval | pass 5/5 | blocked: approval interrupts | 2 / 2 | 2 / 2 | 5,673 / 5,638 | 1.58 s / 4 ms | 40 ms / 3 ms | 560 ms / 2 ms | 2.14 s / 9 ms | 2.04 s / 8 ms | 126.6 MB / 5.7 MB |
| checkpoint_resume | pass 5/5 | blocked: durable checkpoints | 4 / 2 | 5 / 2 | 14,877 / 5,701 | 3.15 s / 7 ms | 251 ms / 4 ms | 466 ms / 4 ms | 3.84 s / 15 ms | 1.99 s / 12 ms | 128.1 MB / 5.6 MB |
| interrupted_run | pass 5/5 | blocked: durable checkpoints | 3 / 3 | 4 / 4 | 12,751 / 12,335 | 3.12 s / 12 ms | 710 ms / 26 ms | 464 ms / 4 ms | 4.31 s / 40 ms | 4.10 s / 23 ms | 128.3 MB / 5.6 MB |
| multi_turn | pass 5/5 | pass 5/5 | 2 / 2 | 5 / 5 | 14,285 / 14,285 | 1.56 s / 6 ms | 212 ms / 8 ms | 464 ms / 4 ms | 2.23 s / 17 ms | 2.02 s / 10 ms | 126.6 MB / 5.6 MB |

## What is missing

| missing capability | tasks that need it | unblocked by it alone |
|---|---|---|
| durable checkpoints | 2: checkpoint_resume, interrupted_run | checkpoint_resume, interrupted_run |
| MCP tools | 1: mcp_tool_call | mcp_tool_call |
| skills | 1: skills | skills |
| memory | 1: memory | memory |
| summarization | 1: summarization | summarization |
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
- **memory:** request 1, messages[0].content: Python "[{\"text\": \"<agent_memory>\\n/project/AGENTS.md\\n\\n# Project Guidelines\\n\\n## Naming Convent…", Blood "Create a configuration file for API settings at /api.txt with content 'API_URL=local'."
- **summarization:** request 5, messages[0].content: Python "<role>\nContext Extraction Assistant\n</role>\n\n<primary_objective>\nYour sole objective in th…", Blood "Read all of /journal.txt yourself, in order, 400 lines at a time. It holds two code words,…"
- **human_approval:** request 2, messages[2].content: Python "User rejected the tool call for `delete` with id call_0_0_1. The tool was not executed. Do…", Blood "Deleted /old.log"
- **checkpoint_resume:** Python sends 3 more, from request 4
- **interrupted_run:** request 3, messages[0].content: Python "First write the word building to /state.txt. Then run the command `sh release.sh`, which t…", Blood "I stopped the release. Do not run it again. Write the word cancelled to /state.txt."
- **multi_turn:** nowhere; every request to the model is the same
