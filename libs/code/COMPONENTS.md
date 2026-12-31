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

## Tests out of reach

Tests that only patch Python internals, each with the Blood test that covers the same behaviour.

| upstream test | Blood test |
|---|---|

## Follow-ups

- `formatting`: past about the year 2255 a timestamp is shown in UTC, and `format_duration` of a number past `i64`
  is wrong where Python prints an exact integer.
- `unicode_security`: a lone surrogate never reaches Blood from the shim; a Blood caller that builds a path from
  undecodable bytes must refuse it itself, as `is_safe_file_path` does upstream.
