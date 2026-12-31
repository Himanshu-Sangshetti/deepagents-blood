# acp: components

Upstream's `libs/acp` (`deepagents_acp`) and where it stands in Blood. Tests:
`conformance/packages.py summary acp`. How a lane plugs in: [`libs/README.md`](../README.md).

- **ported**: behaviour is complete and its upstream tests pass, apart from tests listed as out of reach
- **partial**: some of it works; the note says what
- **to do**: nothing yet

| upstream module | Blood | status | notes |
|---|---|---|---|
| `utils.py` | `src/utils.blood` | partial | the content-block converters; `contains_dangerous_patterns`, `extract_command_types`, `truncate_execute_command_for_display` and `format_execute_result` are to do |
| `server.py` | | to do | |

## Tests out of reach

Tests that only patch Python internals, each with the Blood test that covers the same behaviour.

| upstream test | Blood test |
|---|---|

## Follow-ups
