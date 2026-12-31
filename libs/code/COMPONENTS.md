# code: components

Upstream's `libs/code` (`deepagents_code`) and where it stands in Blood. Tests:
`conformance/packages.py summary code`. How a lane plugs in: [`libs/README.md`](../README.md).

- **ported**: behaviour is complete and its upstream tests pass, apart from tests listed as out of reach
- **partial**: some of it works; the note says what
- **to do**: nothing yet

| upstream module | Blood | status | notes |
|---|---|---|---|
| `formatting` | `src/formatting.blood` | ported | month names and AM/PM are always English; the locale's clock is read with `locale t_fmt` |
| `diff_utils` | `src/diff_utils.blood` | ported | hunk headers take ASCII digits only; `difflib` writes no others |
| `unicode_security` | `src/unicode_security.blood`, `src/unicode_url.blood` | ported | tables from `scripts/gen_unicode_tables.py`; lowercasing, IDNA and `urlsplit` as Python 3.14 |
| `command_registry.py` | `src/command_registry.blood` | ported | six upstream tests read only tables loaded at import, so the scoreboard has them as vacuous |
| `skills/trust.py` | `src/skills/trust.blood` | partial | the default store path reads `DEEPAGENTS_HOME` itself until `_paths` is ported |
| `mcp_tools` | `src/mcp_tools_config.blood`, `src/mcp_tools_names.blood` | partial | config reading, checking, merging, discovery, tool names and filters; connecting, listing and calling tools, trust filtering and the discovery deadline are to do |
| `mcp_middleware` | `src/mcp_middleware.blood` | partial | argument clean-up; the tool-call wrapper (timeout, re-auth message) is to do |
| `mcp_config` | `src/mcp_config.blood` | partial | `preview_env_interpolation`'s tests wait on `config.use_environment` |

## Tests out of reach

Tests that only patch Python internals, each with the Blood test that covers the same behaviour.

| upstream test | Blood test |
|---|---|
| `skills/test_skill_trust.py::...::test_trust_does_not_clobber_on_unreadable_store` | `skills/trust_tests.blood`: a store that cannot be read is left alone by a write |
| `skills/test_skill_trust.py::...::test_revoke_does_not_clobber_on_unreadable_store` | the same test |
| `skills/test_skill_trust.py::...::test_revoke_save_failure_maps_to_error` | a failed save of a revocation is an error, not a removal |
| `skills/test_skill_trust.py::...::test_load_survives_unresolvable_entry` | an entry that cannot be resolved is dropped and the others stay |
| `skills/test_skill_trust.py::...::test_load_survives_entry_that_raises_runtime_error` | the same test |

## Follow-ups

- `formatting`: past about the year 2255 a timestamp is shown in UTC, and `format_duration` of a number past `i64`
  is wrong where Python prints an exact integer.
- `unicode_security`: a lone surrogate never reaches Blood from the shim; a Blood caller that builds a path from
  undecodable bytes must refuse it itself, as `is_safe_file_path` does upstream.
- `mcp_tools`: `.mcp.json` that uses `NaN`, `Infinity`, a lone surrogate or nesting of about 200 levels, which `json` loads and the SDK's parser refuses or changes; its BOM and control-character messages differ. A symlink loop reads as unreadable instead of missing. `_server_startup_timeouts` is to do.
- `mcp_middleware`: a `required` that is a string, or a `properties` or `required` of another wrong type, is treated differently from upstream.
- The `mcp_config` shim sends the whole environment, so one value that is not UTF-8 fails the call.
