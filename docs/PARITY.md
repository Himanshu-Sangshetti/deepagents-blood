# Parity audit

What upstream has that the port does not, found on 2026-12-31 at upstream a0d4e8c, main de633d7. Nothing here is fixed
yet.

## Gaps in already-ported code, worst first

Each was reproduced by running the same Python on upstream and on the shim, unless it says otherwise.

1. **A registered harness profile is silently ignored.** With `register_harness_profile(model, HarnessProfile(
   system_prompt_suffix="SUFFIX-X"))`, upstream's model receives the suffix; Blood's does not, and nothing is raised.
   The same holds by construction for the profile's other fields (`excluded_tools`, `excluded_middleware`,
   `tool_description_overrides`, `extra_middleware`): `graph.py` in the shim never looks a profile up, and
   `_tools.py` and `_excluded_middleware.py` are not ported. Today it takes a replacement for `SummarizationMiddleware`
   to get that far; once summarization lands, every `invoke` does.
2. **`deepagents.graph.BASE_AGENT_PROMPT` is a stub class, not the prompt.** Upstream returns the deprecated prompt
   text with a warning. The shim's `__getattr__` answers any unknown name with a stub, so a caller gets a wrong value
   and no error at the point of use.
3. **The package roots hand out stubs for things that are ported.** `from deepagents import FilesystemMiddleware`,
   `SubAgentMiddleware`, `SubAgent`, `CompiledSubAgent` and `DeepAgentState`, `from deepagents.backends import
   BackendProtocol`, and `from deepagents.middleware import SubAgent, CompiledSubAgent, SubAgentMiddleware` all give
   a class that raises `NotPortedError` when used, although the submodules have the real ones. None of the four package
   roots has `__all__`.
4. **Behaviour in Python.** The surrogate repair of `backends/utils.py::_encodable_text` is `_well_formed` in
   `conformance/shim/deepagents/_blood.py`. By inspection; it breaks the rule that the shim only marshals.
5. **The async eviction path reports the sync method.** For a tool that returns a `str`, upstream's `awrap_tool_call`
   raises `... in _aintercept_large_tool_result ...`, Blood `... in _intercept_large_tool_result ...`.
6. **No mid-walk abort.** Upstream turns an exception during the walk of `FilesystemBackend.grep` and `glob` into
   `Grep of '…' aborted after N matching file(s)` or `Glob of '…' aborted partway`, with the matches so far. Blood has
   neither text. By inspection: the upstream branch is a safety net no test reaches, and Blood's walk skips what it
   cannot list.
7. **`FilesystemMiddleware._apply_eviction_and_truncate` is a `staticmethod` upstream** and an instance method in the
   shim, so calling it on the class raises `TypeError`. Private.
8. **No cap on concurrent glob workers.** Upstream's filesystem middleware holds `_SYNC_GLOB_WORKERS = 4` slots so
   timed-out globs cannot pile up; Blood has no such limit. By inspection.

Already recorded in [`COMPONENTS.md`](COMPONENTS.md) and only counted by the ledger: video reads, `create_deep_agent`
without a model object (upstream warns and uses its default; Blood raises `NotPortedError`), and the modules still to do.

## What was compared and matched

About 540 probes: glob anchors and path validation; filesystem backend errors, symlink loops and links in both modes;
sandbox upload and large-edit failures and the capture command; store reads and edits of malformed items; every
filesystem tool against a failing backend, denied paths, long-line clipping, legacy reads under a token limit,
parallel mutations and eviction of odd tool results; `task` refusals; patching of unanswered calls; interrupt
predicates; harness profile merging and validation. The only other differences were private helpers that the shim does
not expose (`_file_data_reducer`, `_file_url_to_path`).

## The gate

`scripts/parity.py`, run by `scripts/check.sh`, reads upstream with `ast` and checks `conformance/parity.json`:

- every module, class, function, method and module constant is mapped to `file.blood:name`, or `not ported: why`, or
  `n/a: why`;
- every parameter default is recorded, so moving the upstream pin shows what changed; so is every default of the Blood
  functions the ledger names;
- a module constant written as numbers or strings has those values in its counterpart. A lone number needs a `const`.
  Where Blood holds it another way (other units, an enum, a literal in place), `converted` pins the upstream value, the
  Blood text that stands for it, and why;
- every named Blood counterpart is declared;
- a function the shim defines takes upstream's parameters, defaults and `async`-ness;
- every message of a `ported` module (a string with a space and 12 characters or more, outside docstrings and log
  calls) is in a Blood literal outside tests. An exception needs a reason, and goes stale once the text appears.

When a change ports, renames or removes something, update the ledger in the same commit. `scripts/parity.py sync` adds
new symbols as `TODO`, which fails the check; `scripts/parity.py absent` lists missing messages, `partial` modules
included.

What it cannot see:

- A function's counterpart is checked to exist, not to do the job. Many upstream functions map to one larger Blood
  function.
- Constants built by an expression (regular expressions, filled-in templates, type aliases) have no value to compare,
  and members of a collection that are not literals are skipped.
- A message is found anywhere in `src/`, so another module's copy of the same text satisfies it.
- Messages in `partial` modules are not gated.
- Shim signatures are compared only for functions the shim defines itself: a missing method, a stubbed name or a lost
  decorator passes. Gaps 2, 3 and 7 are of this kind (7 is found by the `self` parameter).
- Short strings, such as error codes without a space, are not listed.

## Branches no upstream test reaches

Upstream's whole unit suite (4,350 passed, 4 skipped, 3 xfailed) run on upstream's own package with branch coverage.
`line>target` is a branch never taken; a target of 0 or less leaves the function.

| module | status | branches reached |
|---|---|---|
| `middleware/filesystem.py` | ported | 493 of 558 |
| `backends/filesystem.py` | ported | 213 of 234 |
| `middleware/subagents.py` | partial | 100 of 118 |
| `backends/sandbox.py` | ported | 121 of 136 |
| `profiles/harness/harness_profiles.py` | ported | 128 of 138 |
| `backends/store.py` | ported | 80 of 86 |
| `middleware/_blob_offload.py` | partial | 80 of 86 |
| `backends/state.py` | ported | 28 of 32 |
| `backends/utils.py` | ported | 151 of 154 |
| `backends/_posix_process.py` | partial | 14 of 16 |
| `backends/local_shell.py` | partial | 62 of 64 |
| `middleware/_fs_interrupt.py` | ported | 24 of 26 |
| `middleware/_parent_notifier.py` | partial | 4 of 6 |
| `middleware/_tool_exclusion.py` | partial | 6 of 8 |
| `middleware/patch_tool_calls.py` | ported | 12 of 14 |
| `_api/deprecation.py` | ported | 5 of 6 |
| `_version.py` | ported | 23 of 24 |
| `middleware/_tool_disclosure.py` | partial | 27 of 28 |
| `backends/protocol.py` | ported | 26 of 26 |
| `graph.py` | partial | 100 of 100 |
| `middleware/_message_eviction.py` | partial | 12 of 12 |
| `middleware/_prompt_caching.py` | partial | 16 of 16 |
| `middleware/_utils.py` | ported | 2 of 2 |
| `middleware/unsupported_content.py` | partial | 16 of 16 |
| `profiles/_keys.py` | ported | 10 of 10 |

- `middleware/filesystem.py`: `_normalize_permission_globstar` 200>202; `_parallel_file_mutation_error` 269>270,
  281>282; `_move_media_results_after_tool_results` 322>307; `_bulk_scope` 625>626, 627>628;
  `_leaf_from_parent_listing` 682>683, 686>687; `_find_delete_deny_patterns_for_leaf` 742>743; `denied` 848>850;
  `_clip_grep_match` 967>968, 969>970; `_window_fields` 1083>1084; `_truncate_paginated_read` 1333>1372, 1346>1347;
  `_file_data_reducer` 1423>1424, 1423>1426, 1427>1428, 1427>1432, 1428>1429, 1428>1431; `_build_evicted_human_content`
  1946>1947; `sync_ls` 2250>2251; `async_ls` 2291>2292; `_truncate` 2327>2328, 2327>2332, 2329>2330, 2329>2332,
  2332>2333, 2332>2337; `_handle_read_result` 2354>2355; `async_write_file` 2564>2565; `async_edit_file` 2661>2662;
  `sync_glob` 2804>2805, 2849>2850, 2871>2872; `async_glob` 2915>2916, 2950>2951; `_with_filtered_grep_description`
  3131>3132, 3135>3141; `_with_filtered_execute_description` 3207>3208, 3211>3217; `_tool_name` 3228>3230, 3231>3232,
  3231>3233; `_resolve_capture` 3281>3282, 3286>3287, 3295>3297, 3298>3299; `sync_execute` 3394>3395; `async_execute`
  3457>3458, 3482>3483; `_process_large_message` 3733>3734, 3748>3749; `_aprocess_large_message` 3764>3765, 3778>3779;
  `_check_eviction_needed` 3802>3803, 3808>3816; `_evict_and_truncate_messages` 3898>3895;
  `_aevict_and_truncate_messages` 3924>3921; `_intercept_large_tool_result` 3978>4001, 3980>3981;
  `_aintercept_large_tool_result` 4019>4042, 4021>4022; `awrap_tool_call` 4094>4095
- `backends/filesystem.py`: `ls` 407>411, 427>434, 451>412, 490>412; `read` 551>552; `write` 614>616; `edit` 652>653,
  669>671; `grep` 777>778; `_read_grep_context` 891>892; `_ripgrep_search` 1150>1152; `_parse_rg_match` 1225>1229,
  1235>1236, 1267>1268; `_reap_ripgrep` 1290>1292; `glob` 1514>1515; `upload_files` 1631>1633, 1640>1641;
  `download_files` 1677>1678; `_raise_if_symlink_loop` 1751>-1732, 1751>1752
- `middleware/subagents.py`: `_refusal_notice_for` 117>119; `_is_unchanged` 497>498; `_reject_unknown_keys` 532>542;
  `create_sub_agent` 668>671; `_get_subagent_response_format` 691>692; `_arun_subagent` 734>735; `_build_task_tool`
  779>781, 781>782, 781>784; `task` 954>955, 957>958, 983>984; `atask` 993>994, 995>996, 998>999, 1024>1025;
  `wrap_model_call` 1177>1178; `awrap_model_call` 1188>1189
- `backends/sandbox.py`: `_parse_glob_output` 1242>1243; `_build_capture_execute_cmd` 1482>1483;
  `aexecute_with_offload` 1695>1696; `write` 1802>1804; `awrite` 1815>1816, 1818>1819, 1822>1823; `_edit_via_upload`
  1949>1950, 1958>1959; `_aedit_via_upload` 1988>1989, 1991>1992, 2002>2003, 2002>2008, 2011>2012, 2015>2016
- `profiles/harness/harness_profiles.py`: `__post_init__` 323>329, 333>334, 335>336; `_coerce_str_or_none` 821>823;
  `_coerce_str_mapping` 831>832; `_coerce_frozen_strset` 847>848; `_coerce_general_purpose_subagent` 863>865;
  `_validate_config_middleware_string` 894>895; `_merge_general_purpose_subagent_profiles` 1233>1234;
  `_harness_profile_for_model` 1367>1364
- `backends/store.py`: `_get_namespace` 180>188; `_convert_store_item_to_file_data` 207>208;
  `_convert_file_data_to_store_value` 247>249; `_asearch_store_paginated` 321>323; `aread` 444>445; `edit` 511>512
- `middleware/_blob_offload.py`: `_inline_payload` 81>82; `_ref_holder` 103>104; `_stub_messages` 169>171;
  `_stored_digests` 178>177; `_offload_tool_result` 217>219; `_aoffload_tool_result` 226>229
- `backends/state.py`: `_get_config` 70>71; `read` 196>197; `upload_files` 351>353; `download_files` 370>371
- `backends/utils.py`: `_glob_anchor` 901>902; `validate_path` 1001>1002; `_normalize_path` 1034>1035
- `backends/_posix_process.py`: `_decode_output` 16>17; `_read` 53>46
- `backends/local_shell.py`: `_decode_stream` 208>209; `__init__` 428>429
- `middleware/_fs_interrupt.py`: `when` 99>100, 125>126
- `middleware/_parent_notifier.py`: `_areport` 83>84, 86>87
- `middleware/_tool_exclusion.py`: `_tool_name` 27>28; `awrap_model_call` 70>73
- `middleware/patch_tool_calls.py`: `before_agent` 20>21, 40>41
- `_api/deprecation.py`: `reset_deprecation_dedupe` 113>98
- `_version.py`: `_file_url_to_path` 87>89
- `middleware/_tool_disclosure.py`: `tool_name` 96>98

Among those not probed, so unchecked against Blood: the filesystem glob's cancellation and ripgrep frame parsing, the capture
command's delimiter collision, routing of capture offload through a composite backend (not ported), a declarative
subagent's `response_format` (not ported) and blob offload's handling of blocks that are not objects.
