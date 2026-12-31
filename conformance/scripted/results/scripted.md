# End-to-end tasks, Python against Blood: scripted

Mode: scripted. Model: `gpt-4.1-mini`. 5 run(s) of each task on each side, alternating; numbers are medians.
Upstream deepagents a0d4e8c9654b against this repo at 6b63d1681ffd. Machine: Linux-6.1.158+-x86_64-with-glibc2.39, 4 CPUs, Python 3.12.3.

Each cell reads Python / Blood. The numbers of a blocked or failed task are not a comparison: Blood did less work.
Startup is the sum over the run's agent processes of process start to ready, before any model call is answered; work is the rest of the run (tools, request handling, and waiting for the model reply); total is startup plus work.
The model is a local script, so tokens are an estimate (four characters each), made the same way for both.

| task | Python | Blood | tool calls | model turns | tokens | startup | work | total | CPU | peak memory |
|---|---|---|---|---|---|---|---|---|---|---|
| multi_file_edit | pass 5/5 | pass 5/5 | 6 / 6 | 3 / 3 | 9,154 / 9,154 | 1.63 s / 4 ms | 660 ms / 10 ms | 2.31 s / 16 ms | 2.20 s / 7 ms | 126.5 MB / 3.5 MB |
| search_then_edit | pass 5/5 | pass 5/5 | 6 / 6 | 5 / 5 | 15,261 / 15,261 | 1.59 s / 3 ms | 746 ms / 11 ms | 2.33 s / 14 ms | 2.13 s / 6 ms | 126.6 MB / 3.4 MB |
| recover_from_tool_error | pass 5/5 | pass 5/5 | 6 / 6 | 7 / 7 | 21,419 / 21,079 | 1.58 s / 4 ms | 811 ms / 10 ms | 2.36 s / 15 ms | 2.07 s / 7 ms | 126.5 MB / 3.4 MB |
| long_file_paging | pass 5/5 | pass 5/5 | 3 / 3 | 4 / 4 | 13,760 / 13,760 | 1.59 s / 4 ms | 666 ms / 7 ms | 2.26 s / 10 ms | 2.11 s / 5 ms | 126.4 MB / 3.5 MB |
| large_tool_output | pass 5/5 | blocked: shell commands (execute), offloading large tool results | 3 / 3 | 4 / 4 | 13,514 / 11,540 | 1.61 s / 4 ms | 738 ms / 7 ms | 2.32 s / 11 ms | 2.20 s / 6 ms | 127.0 MB / 3.4 MB |
| shell_and_timeout | pass 5/5 | blocked: shell commands (execute) | 3 / 3 | 4 / 4 | 12,804 / 11,598 | 1.69 s / 4 ms | 2.71 s / 7 ms | 4.41 s / 11 ms | 2.30 s / 5 ms | 126.3 MB / 3.4 MB |
| one_subagent | pass 5/5 | pass 5/5 | 3 / 3 | 5 / 5 | 13,388 / 13,381 | 1.67 s / 4 ms | 726 ms / 8 ms | 2.32 s / 12 ms | 2.13 s / 7 ms | 126.5 MB / 3.6 MB |
| parallel_subagents | pass 5/5 | pass 5/5 | 7 / 7 | 9 / 9 | 23,322 / 23,302 | 1.73 s / 4 ms | 1.87 s / 1.01 s | 3.64 s / 1.02 s | 2.51 s / 11 ms | 127.1 MB / 4.1 MB |
| mcp_tool_call | pass 5/5 | blocked: MCP tools | 2 / 2 | 3 / 3 | 8,921 / 8,512 | 2.52 s / 4 ms | 850 ms / 5 ms | 3.35 s / 9 ms | 3.25 s / 5 ms | 171.4 MB / 3.4 MB |
| skills | pass 5/5 | blocked: skills | 3 / 3 | 3 / 3 | 10,492 / 8,830 | 1.58 s / 5 ms | 626 ms / 7 ms | 2.25 s / 11 ms | 2.14 s / 7 ms | 126.6 MB / 3.5 MB |
| memory | pass 5/5 | blocked: memory | 1 / 1 | 2 / 2 | 8,379 / 5,577 | 1.61 s / 4 ms | 548 ms / 5 ms | 2.17 s / 9 ms | 2.11 s / 5 ms | 126.3 MB / 3.5 MB |
| summarization | pass 5/5 | blocked: summarization | 8 / 8 | 10 / 9 | 88,191 / 121,706 | 1.61 s / 5 ms | 1.09 s / 22 ms | 2.66 s / 27 ms | 2.25 s / 11 ms | 127.2 MB / 4.1 MB |
| human_approval | pass 5/5 | blocked: approval interrupts, conversation threads | 2 / 2 | 2 / 2 | 5,673 / 5,638 | 1.65 s / 4 ms | 501 ms / 3 ms | 2.12 s / 7 ms | 2.06 s / 5 ms | 126.5 MB / 3.4 MB |
| checkpoint_resume | pass 5/5 | blocked: conversation threads, durable checkpoints | 4 / 2 | 5 / 2 | 14,877 / 5,701 | 3.45 s / 4 ms | 757 ms / 7 ms | 4.21 s / 12 ms | 4.05 s / 6 ms | 128.3 MB / 3.5 MB |
| interrupted_run | pass 5/5 | blocked: shell commands (execute), conversation threads, durable checkpoints | 3 / 3 | 4 / 5 | 12,751 / 14,083 | 3.28 s / 8 ms | 1.15 s / 10 ms | 4.51 s / 18 ms | 4.29 s / 10 ms | 128.2 MB / 3.5 MB |
| multi_turn | pass 5/5 | blocked: conversation threads | 2 / 2 | 5 / 5 | 14,285 / 13,869 | 1.68 s / 11 ms | 725 ms / 11 ms | 2.42 s / 22 ms | 2.24 s / 14 ms | 126.6 MB / 3.5 MB |

## What is missing

| missing capability | tasks that need it | unblocked by it alone |
|---|---|---|
| conversation threads | 4: human_approval, checkpoint_resume, interrupted_run, multi_turn | multi_turn |
| shell commands (execute) | 3: large_tool_output, shell_and_timeout, interrupted_run | shell_and_timeout |
| durable checkpoints | 2: checkpoint_resume, interrupted_run | none |
| offloading large tool results | 1: large_tool_output | none |
| MCP tools | 1: mcp_tool_call | mcp_tool_call |
| skills | 1: skills | skills |
| memory | 1: memory | memory |
| summarization | 1: summarization | summarization |
| approval interrupts | 1: human_approval | none |

## First point where the two diverge

Every request body is compared as JSON, in order. Random session ids and times are masked first.

- **multi_file_edit:** nowhere; every request to the model is the same
- **search_then_edit:** nowhere; every request to the model is the same
- **recover_from_tool_error:** request 2, messages[2].content: Python "No matches found\n\nNote: grep matches literal text, not regex, so characters like `|`, `.*`…", Blood "No matches found"
- **long_file_paging:** nowhere; every request to the model is the same
- **large_tool_output:** request 1, tools[6].function.description: Python "…aracters literally.\n- For regex search, use the execute tool with `rg '<regex>'`, or `grep…", Blood "…aracters literally.\n\nReturns matching files or content per `output_mode`. Offloaded large …"
- **shell_and_timeout:** request 1, tools[6].function.description: Python "…aracters literally.\n- For regex search, use the execute tool with `rg '<regex>'`, or `grep…", Blood "…aracters literally.\n\nReturns matching files or content per `output_mode`. Offloaded large …"
- **one_subagent:** request 3, messages[2].name: Python "general-purpose", Blood nothing
- **parallel_subagents:** request 3, messages[2].name: Python "general-purpose", Blood nothing
- **mcp_tool_call:** request 1, tools[8]: Python "{\"function\": {\"description\": \"Get a Sentry issue by its ID.\", \"name\": \"sentry_get_issue\", …", Blood nothing
- **skills:** request 1, messages[0].content: Python "[{\"text\": \"## Skills System\\n\\nYou have access to a skills library that provides specializ…", Blood "What ports do the frontend and the backend deploys use? Write them to /ports.txt as one li…"
- **memory:** request 1, messages[0].content: Python "[{\"text\": \"<agent_memory>\\n/project/AGENTS.md\\n\\n# Project Guidelines\\n\\n## Naming Convent…", Blood "Create a configuration file for API settings at /api.txt with content 'API_URL=local'."
- **summarization:** request 5, messages[0].content: Python "<role>\nContext Extraction Assistant\n</role>\n\n<primary_objective>\nYour sole objective in th…", Blood "Read all of /journal.txt yourself, in order, 400 lines at a time. It holds two code words,…"
- **human_approval:** request 2, messages[2].content: Python "User rejected the tool call for `delete` with id call_0_0_1. The tool was not executed. Do…", Blood "Deleted /old.log"
- **checkpoint_resume:** Python sends 3 more, from request 4
- **interrupted_run:** request 1, tools[6].function.description: Python "…aracters literally.\n- For regex search, use the execute tool with `rg '<regex>'`, or `grep…", Blood "…aracters literally.\n\nReturns matching files or content per `output_mode`. Offloaded large …"
- **multi_turn:** request 2, messages[0].content: Python "My project is called Heron and it listens on port 4310. Do not write any file yet, only co…", Blood "The port is 4311 now. Update the file."
