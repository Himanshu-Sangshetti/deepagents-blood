# Parity audit

What upstream has that the port does not, at upstream a0d4e8c and main 8f5c0b9. Nothing here is fixed yet.

## Gaps in already-ported code, worst first

Each was reproduced by running the same Python on upstream and on the shim, unless it says otherwise.

1. **`create_deep_agent` refuses options upstream takes.** `response_format` and `memory` with a `backend` raise
   `NotPortedError`. The agent has no `stream` or `get_graph`, so both raise `AttributeError`. Async subagents work
   under the shim; Blood's own `create_deep_agent` takes none. All are recorded in [`COMPONENTS.md`](COMPONENTS.md).
2. **`from deepagents.backends import BackendProtocol` is a stub**, though `deepagents.backends.protocol` has the real
   class. Upstream's `BackendProtocol().delete(...)` raises `NotImplementedError`; Blood's raises `NotPortedError`. None
   of the four package roots has `__all__`, so `from deepagents import *` differs.
3. **Behaviour in Python.** The surrogate repair of `backends/utils.py::_encodable_text` is `_well_formed` in
   `conformance/shim/deepagents/_blood.py`. `graph.py` in the shim also assembles each subagent's spec. By inspection;
   it breaks the rule that the shim only marshals.
4. **The Nemotron middleware has no Blood `Middleware` layer.** Its decisions are Blood functions and the classes that
   call them are declared in the shim, so an agent with no Python cannot run them. By inspection.
5. **The async eviction path reports the sync method.** For a tool that returns a `str`, upstream's `awrap_tool_call`
   raises `... in _aintercept_large_tool_result ...`, Blood `... in _intercept_large_tool_result ...`.
6. **No mid-walk abort.** Upstream turns an exception during the walk of `FilesystemBackend.grep` and `glob` into
   `Grep of '…' aborted after N matching file(s)` or `Glob of '…' aborted partway`, with the matches so far. Blood has
   neither text. By inspection: no upstream test reaches that branch.
7. **No cap on concurrent glob workers.** Upstream's filesystem middleware holds `_SYNC_GLOB_WORKERS = 4` slots so
   timed-out globs cannot pile up; Blood has no such limit. By inspection.
8. **Private methods that are static or class methods upstream need an instance in the shim**:
   `FilesystemMiddleware._apply_eviction_and_truncate`, `NemotronTextToolCallParser._repair` (which also takes other
   parameters) and the `_nudge` of three Nemotron guards.

Fixed since the first audit, at main de633d7: a registered harness profile was silently ignored,
`deepagents.graph.BASE_AGENT_PROMPT` was a stub class, and the package roots handed out stubs for the middleware.

## What was compared and matched

The first audit's probes, run again: glob anchors and path validation; filesystem backend errors, symlink loops and links
in both modes; sandbox upload and large-edit failures and the capture command; store reads and edits of malformed items;
every filesystem tool against a failing backend, denied paths, long-line clipping, legacy reads under a token limit,
parallel mutations and eviction of odd tool results; `task` refusals; patching of unanswered calls; interrupt
predicates; harness profile merging and validation. New: the built-in profiles' suffixes and descriptions, the default
summary prompt, and the Nemotron budget and retry defaults. Apart from the gaps above, the differences left are private
helpers that the shim does not expose (`_file_data_reducer`, `_file_url_to_path`, `_MEDIA_REFERENCE_SUMMARY_PROMPT`).

The modules ported since the first audit (summarization, skills, memory, rubric, composite, models, profiles) are mapped
and their messages gated, but were **not** probed side by side here, beyond the above.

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
  calls) is in a Blood literal outside tests, nested ones included. An
  exception needs a reason, and goes stale once the text appears.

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
- A ledger entry left `not ported` after the code lands passes. Its module's messages stay unchecked until someone maps
  it; this happened to some twenty modules between the two audits.
- Shim signatures are compared only for functions the shim defines itself: a missing method, a stubbed name or a lost
  decorator passes. Gap 2 is of this kind.
- Short strings, such as error codes without a space, are not listed.

## Branches no upstream test reaches

Upstream's whole unit suite (4,350 passed, 4 skipped, 3 xfailed) run on upstream's own package with branch coverage.
`line>target` is a branch never taken; a target of 0 or less leaves the function.

| module | status | branches reached |
|---|---|---|
| `profiles/harness/_nvidia_nemotron_3_ultra.py` | partial | 226 of 360 |
| `middleware/filesystem.py` | ported | 493 of 558 |
| `middleware/summarization.py` | ported | 278 of 308 |
| `middleware/rubric.py` | partial | 134 of 158 |
| `backends/filesystem.py` | ported | 213 of 234 |
| `middleware/subagents.py` | partial | 100 of 118 |
| `backends/composite.py` | ported | 142 of 158 |
| `backends/sandbox.py` | ported | 121 of 136 |
| `middleware/_overflow_clip.py` | ported | 38 of 48 |
| `profiles/harness/harness_profiles.py` | ported | 128 of 138 |
| `backends/store.py` | ported | 80 of 86 |
| `middleware/_blob_offload.py` | partial | 80 of 86 |
| `middleware/skills.py` | ported | 160 of 166 |
| `backends/state.py` | ported | 28 of 32 |
| `middleware/memory.py` | ported | 38 of 42 |
| `_excluded_middleware.py` | ported | 33 of 36 |
| `backends/utils.py` | ported | 151 of 154 |
| `backends/_posix_process.py` | partial | 14 of 16 |
| `backends/local_shell.py` | partial | 62 of 64 |
| `middleware/_fs_interrupt.py` | ported | 24 of 26 |
| `middleware/_parent_notifier.py` | ported | 4 of 6 |
| `middleware/_tool_exclusion.py` | partial | 6 of 8 |
| `middleware/patch_tool_calls.py` | ported | 12 of 14 |
| `_api/deprecation.py` | ported | 5 of 6 |
| `_version.py` | ported | 23 of 24 |
| `middleware/_skill_tools.py` | ported | 49 of 50 |
| `middleware/_tool_disclosure.py` | partial | 27 of 28 |
| `profiles/provider/provider_profiles.py` | ported | 23 of 24 |
| `_models.py` | ported | 26 of 26 |
| `_tools.py` | ported | 12 of 12 |
| `backends/protocol.py` | ported | 26 of 26 |
| `graph.py` | partial | 100 of 100 |
| `middleware/_message_eviction.py` | ported | 12 of 12 |
| `middleware/_prompt_caching.py` | partial | 16 of 16 |
| `middleware/_utils.py` | ported | 2 of 2 |
| `middleware/unsupported_content.py` | partial | 16 of 16 |
| `profiles/_builtin_profiles.py` | ported | 14 of 14 |
| `profiles/_keys.py` | ported | 10 of 10 |
| `profiles/harness/_anthropic_haiku_4_5.py` | ported | 0 of 0 |
| `profiles/harness/_anthropic_opus_4_7.py` | ported | 0 of 0 |
| `profiles/harness/_anthropic_sonnet_4_6.py` | ported | 0 of 0 |
| `profiles/harness/_fireworks_kimi_k3p1_pro.py` | ported | 0 of 0 |
| `profiles/harness/_openai_codex.py` | ported | 2 of 2 |
| `profiles/harness/_openai_gpt_6_1_sol.py` | ported | 0 of 0 |
| `profiles/provider/_nvidia.py` | ported | 0 of 0 |
| `profiles/provider/_openai.py` | ported | 0 of 0 |
| `profiles/provider/_openrouter.py` | ported | 8 of 8 |

- `profiles/harness/_nvidia_nemotron_3_ultra.py`: `_tool_content_is_empty` 70>71, 72>74, 74>75, 74>81, 75>76, 75>80,
  76>77, 76>78, 78>75, 78>79; `_fix_args` 93>94, 104>105; `_annotate` 172>173, 174>175, 177>178;
  `_is_rate_limit_exception` 232>234, 235>236, 235>237; `wrap_model_call` 254>262, 258>259, 1325>1326, 1327>1329;
  `awrap_model_call` 271>272, 271>279, 275>276, 275>277, 1085>1086, 1085>1087, 1337>1338, 1337>1339, 1339>1340,
  1339>1341; `_alternate_function_name` 544>545; `_alternate_function_args` 554>555, 558>551; `_parse_json_tool_calls`
  579>580, 585>586; `_strip_reasoning_tags` 600>601, 604>606; `_repair_message` 617>618, 623>627, 716>717, 720>722,
  722>723, 722>725; `_with_repaired_messages` 646>647; `_repair` 681>682, 686>688, 688>689, 688>690, 747>748, 747>752,
  752>753, 752>754, 754>755, 754>756; `_message_text` 777>779, 779>780, 779>781; `_tool_name_is_mutation` 844>845;
  `_messages_since_last_user` 857>861; `_tool_call_for_message` 865>868, 866>865; `_tool_name` 872>881, 875>877,
  878>879, 878>880; `_mutation_literal_values` 926>927, 930>931; `_parse_tool_value` 942>943; `_coerce_int` 953>954;
  `_tool_results` 965>963, 973>969; `_last_domain_mutation_result` 979>983, 981>979; `_format_budget_value` 989>990;
  `_budget_fallback_text` 1001>1002, 1006>1008; `_messages` 1039>1043, 1041>1043; `_exceeded_reason` 1050>1051;
  `_should_prefer_domain_tools` 1109>1110, 1112>1113; `_should_prefer_filesystem_tools` 1142>1143, 1146>1147;
  `_should_compact_on_transition` 1179>1180; `_transition_nudge` 1191>1192; `_action_commit_nudge` 1212>1213,
  1215>1216, 1217>1218, 1222>1223; `_tool_chain_nudge` 1238>1239, 1250>1251; `_domain_tool_completion_nudge` 1266>1267,
  1278>1279, 1282>1283; `_merge_updates` 1298>1299; `_nudge` 1397>1398, 1400>1401, 1609>1610, 1612>1613, 1615>1616,
  1620>1621, 1720>1721, 1723>1724; `_current_entity_ids` 1457>1458, 1463>1455; `_relation_bindings` 1472>1473,
  1475>1476; `_display_resolved_ids` 1490>1492, 1494>1487, 1494>1495; `_missing_current_branch_resolutions` 1502>1503,
  1511>1512, 1518>1519, 1520>1516, 1524>1525; `_missing_display_resolutions` 1539>1540, 1549>1551, 1552>1553,
  1552>1554, 1555>1536, 1555>1556; `_resolution_steps` 1565>1566, 1570>1574, 1575>1563, 1575>1576; `_before_nudge`
  1588>1589, 1588>1590, 1591>1592, 1591>1593, 1595>1596, 1595>1597; `_mutation_result_nudge` 1700>1715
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
- `middleware/summarization.py`: `_extract_data_url` 408>409, 424>425, 426>427, 426>429; `_cutoff_message_id` 622>624;
  `_with_fitting_reply_limit` 982>983; `_apply_event_to_messages` 1169>1171; `_should_truncate_args` 1227>1236,
  1229>1230, 1232>1233; `_determine_truncate_cutoff_index` 1255>1256, 1259>1285, 1263>1265, 1266>1267, 1266>1268,
  1273>1274, 1278>1283; `_truncate_args` 1377>1378; `_aoffload_inline_media` 1515>1516; `_aoffload_to_backend`
  1674>1685; `_call_with_budget` 1788>1789; `_acall_with_budget` 1819>1820; `_summary_text` 2147>2148;
  `create_summarization_tool_middleware` 2341>2342; `_compact_trigger_clause` 2559>2561; `_is_compaction_clause_met`
  2574>2575, 2579>2580; `_is_eligible_for_compaction` 2599>2600; `wrap_model_call` 2689>2691; `awrap_model_call`
  2712>2714
- `middleware/rubric.py`: `_strategy_from_result` 394>395, 397>398, 400>401; `_strategy_from_exception` 415>416,
  418>419, 422>423, 424>425, 426>427; `_strategy_from_model` 480>481; `aafter_agent` 708>709; `_extract_graded`
  1083>1086; `_revision_prompt` 1175>1179, 1189>1192; `_handle_grader_exception` 1311>1312; `_emit` 1337>1338;
  `_build_grader_transcript` 1380>1388, 1381>1382, 1383>1384, 1398>1399; `_role_label` 1407>1409, 1409>1410, 1409>1412;
  `_coerce_text` 1428>1424, 1430>1438
- `backends/filesystem.py`: `ls` 407>411, 427>434, 451>412, 490>412; `read` 551>552; `write` 614>616; `edit` 652>653,
  669>671; `grep` 777>778; `_read_grep_context` 891>892; `_ripgrep_search` 1150>1152; `_parse_rg_match` 1225>1229,
  1235>1236, 1267>1268; `_reap_ripgrep` 1290>1292; `glob` 1514>1515; `upload_files` 1631>1633, 1640>1641;
  `download_files` 1677>1678; `_raise_if_symlink_loop` 1751>-1732, 1751>1752
- `middleware/subagents.py`: `_refusal_notice_for` 117>119; `_is_unchanged` 497>498; `_reject_unknown_keys` 532>542;
  `create_sub_agent` 668>671; `_get_subagent_response_format` 691>692; `_arun_subagent` 734>735; `_build_task_tool`
  779>781, 781>782, 781>784; `task` 954>955, 957>958, 983>984; `atask` 993>994, 995>996, 998>999, 1024>1025;
  `wrap_model_call` 1177>1178; `awrap_model_call` 1188>1189
- `backends/composite.py`: `_merge_truncation_reason` 139>140; `_coerce_ls_result` 296>298; `ls` 326>327; `als`
  363>364; `_coerce_grep_result` 423>425, 425>426, 425>427; `grep` 548>549; `agrep` 596>598, 611>612; `glob` 641>642;
  `aglob` 675>694, 684>685, 702>703; `edit` 765>767; `aedit` 779>781
- `backends/sandbox.py`: `_parse_glob_output` 1242>1243; `_build_capture_execute_cmd` 1482>1483;
  `aexecute_with_offload` 1695>1696; `write` 1802>1804; `awrite` 1815>1816, 1818>1819, 1822>1823; `_edit_via_upload`
  1949>1950, 1958>1959; `_aedit_via_upload` 1988>1989, 1991>1992, 2002>2003, 2002>2008, 2011>2012, 2015>2016
- `middleware/_overflow_clip.py`: `_derive_overflow_clip_threshold_tokens` 44>46, 46>47, 46>50, 47>48, 47>49;
  `_build_tool_call_index` 71>69; `_clip_overflow_tail` 157>158, 165>166; `_aclip_overflow_tail` 190>191, 198>199
- `profiles/harness/harness_profiles.py`: `__post_init__` 323>329, 333>334, 335>336; `_coerce_str_or_none` 821>823;
  `_coerce_str_mapping` 831>832; `_coerce_frozen_strset` 847>848; `_coerce_general_purpose_subagent` 863>865;
  `_validate_config_middleware_string` 894>895; `_merge_general_purpose_subagent_profiles` 1233>1234;
  `_harness_profile_for_model` 1367>1364
- `backends/store.py`: `_get_namespace` 180>188; `_convert_store_item_to_file_data` 207>208;
  `_convert_file_data_to_store_value` 247>249; `_asearch_store_paginated` 321>323; `aread` 444>445; `edit` 511>512
- `middleware/_blob_offload.py`: `_inline_payload` 81>82; `_ref_holder` 103>104; `_stub_messages` 169>171;
  `_stored_digests` 178>177; `_offload_tool_result` 217>219; `_aoffload_tool_result` 226>229
- `middleware/skills.py`: `_parse_skill_metadata` 501>502, 513>514; `_validate_metadata` 582>588;
  `_skill_metadata_from_response` 659>660; `format_skills_list` 1158>1159; `abefore_agent` 1313>1315
- `backends/state.py`: `_get_config` 70>71; `read` 196>197; `upload_files` 351>353; `download_files` 370>371
- `middleware/memory.py`: `before_agent` 320>322, 324>318; `abefore_agent` 354>356, 358>352
- `_excluded_middleware.py`: `_validate_excluded_middleware_config` 59>61; `_apply_excluded_middleware` 152>154,
  157>159
- `backends/utils.py`: `_glob_anchor` 901>902; `validate_path` 1001>1002; `_normalize_path` 1034>1035
- `backends/_posix_process.py`: `_decode_output` 16>17; `_read` 53>46
- `backends/local_shell.py`: `_decode_stream` 208>209; `__init__` 428>429
- `middleware/_fs_interrupt.py`: `when` 99>100, 125>126
- `middleware/_parent_notifier.py`: `_areport` 83>84, 86>87
- `middleware/_tool_exclusion.py`: `_tool_name` 27>28; `awrap_model_call` 70>73
- `middleware/patch_tool_calls.py`: `before_agent` 20>21, 40>41
- `_api/deprecation.py`: `reset_deprecation_dedupe` 113>98
- `_version.py`: `_file_url_to_path` 87>89
- `middleware/_skill_tools.py`: `_call_resolver` 88>90
- `middleware/_tool_disclosure.py`: `tool_name` 96>98
- `profiles/provider/provider_profiles.py`: `__post_init__` 158>-132

Among those not probed, so unchecked against Blood: the filesystem glob's cancellation and ripgrep frame parsing, the
capture command's delimiter collision, a declarative subagent's `response_format` (not ported), blob offload's handling
of blocks that are not objects, and the unreached branches of the modules ported since the first audit.
