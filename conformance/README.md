# Conformance

Runs upstream's own unit tests, unmodified, against the Blood binary, and keeps the result per test in
`scoreboard.json`. That file is the measure of the port: 100% means every test upstream passes, Blood passes.

```sh
conformance/setup.sh              # once: upstream at the pinned commit, and its locked test dependencies
blood build
conformance/run.py                # the gate: fails if a test recorded as `pass` no longer passes
conformance/run.py --record       # after a port: writes the new passes
conformance/run.py backends/test_utils.py      # one file, with tracebacks
conformance/run.py --summary      # passes per test file
```

## How a Python test reaches Blood

`shim/deepagents` is what the tests import. It declares upstream's names and signatures and sends each call to
`./deepagents rpc` as one JSON line. Names Blood does not have yet are stubs that fail when used.

Two things keep the score honest:

- Upstream's package is not importable during a run. The suite is copied away from it and it is not installed.
- A test that passes without a single answer from Blood is `vacuous`, not `pass`.

So the shim must stay free of behaviour. If a shim function does more than reshape arguments and results, the code
belongs in Blood. `lint_shim.py` rejects the imports that would make cheating easy.

Tests also change settings by patching module constants, such as `DEFAULT_GREP_TIMEOUT`. The shim sends their
current values with each call. `shutil.which` patched to find nothing, or `_ripgrep_search` replaced to answer
`(None, False)`, both mean "search without ripgrep" and are sent as that.

## Statuses

| status | meaning |
|---|---|
| `pass` | the test passed and Blood answered at least one call in it |
| `vacuous` | it passed without reaching Blood, or `hollow.json` says why its pass proves nothing yet |
| `fail` | everything else, including files that do not collect yet |
| `na` | not applicable: it can only test Python internals, and `na.json` maps it to the Blood tests of its behaviour |

The list of tests comes from running upstream against itself (`run.py --inventory`), so an uncollected file counts
as failures instead of disappearing. Tests upstream skips on Linux are left out.

Some tests patch Python internals (`subprocess.Popen` inside a module, say) that do not exist in a Blood process.
`na.json` lists those whose behaviour a Blood test or a check scenario covers, saying what each replaces and naming the
cover as `file: name`: a `test` block under `src/`, or a scenario of a `check_*.py` that the gate runs. `run.py` fails
when `na.json` and the scoreboard disagree, when a named test or scenario is gone, and when an `na` test passes.

A test does not go there when its behaviour can be made to reach Blood, when Blood behaves differently, or when nothing
checks the behaviour. It stays `fail`. Totals are reported as passing of applicable and passing of all.

## The other packages

`packages.py` does the same for every package under `libs/`, each with its own suite, venv (under upstream's Python
for that package), scoreboard and shim. See [`libs/README.md`](../libs/README.md).

## Other checks here

- `check_profiles.py` checks that harness profiles keep the caller's own objects on their way through Blood.
- `scripted/run.py` replays recorded upstream agent runs and compares requests, files and results.
- `scripted/run.py` replays recorded upstream agent runs and compares requests, files and results. It also runs the
  end-to-end tasks, and `--compare` runs them head to head against upstream Python: see [`docs/E2E.md`](../docs/E2E.md).
- `fuzz_glob.py` compares the glob matcher with `wcmatch` on random patterns.
- `fuzz_video.py` gives damaged videos to the decoder under AddressSanitizer and to the Blood program.
- `fake_model/server.py` is the scripted model server behind both the checks and the benchmarks.
