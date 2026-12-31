# partners/vercel: components

Upstream's `libs/partners/vercel` (`langchain_vercel_sandbox`) and where it stands in Blood. Tests:
`conformance/packages.py summary partners/vercel`. How a lane plugs in: [`libs/README.md`](../../README.md).

- **ported**: behaviour is complete and its upstream tests pass, apart from tests listed as out of reach
- **partial**: some of it works; the note says what
- **to do**: nothing yet

| upstream module | Blood | status | notes |
|---|---|---|---|

## Tests out of reach

Tests that only patch Python internals, each with the Blood test that covers the same behaviour.

| upstream test | Blood test |
|---|---|

## Follow-ups
