# Benchmarks

Upstream Python deepagents 0.7.58 against this port, at `f1dce7c`. It compares two implementations, not two languages.

- Both sides run the same scripted conversation. The model is a local server for the standalone binary and lives inside
  the Python process for the package. No real model is called.
- Medians; the two sides alternate. 16 vCPU Linux x86-64, Python 3.12.3.
- Peak memory for several processes is the sum of each process's peak, so shared pages count more than once.
- Raw samples: [bench/results/2026-12-31-final.json](../bench/results/2026-12-31-final.json).

## Standalone binary

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS | wall | memory |
|---|---|---|---|---|
| 1 agent | 2.24 s / 3.42 s / 114 MB | 13 ms / 11 ms / 16 MB | 166x faster | 7.1x less |
| 10 processes | 2.67 s / 27.97 s / 1141 MB | 32 ms / 116 ms / 159 MB | 83x faster | 7.2x less |
| 50 processes | 8.66 s / 135.73 s / 5707 MB | 153 ms / 578 ms / 797 MB | 56x faster | 7.2x less |
| 50 subagents in 1 process | 3.07 s / 4.41 s / 120 MB | 76 ms / 177 ms / 43 MB | 41x faster | 2.8x less |
| 50 tool turns | 2.51 s / 3.58 s / 115 MB | 73 ms / 57 ms / 16 MB | 35x faster | 7.2x less |
| 200 tool turns | 9.84 s / 11.04 s / 117 MB | 318 ms / 246 ms / 17 MB | 31x faster | 6.7x less |
| 800 tool turns | 123.50 s / 124.29 s / 121 MB | 2.82 s / 2.48 s / 23 MB | 44x faster | 5.2x less |
| 1 agent, 500 ms model | 4.71 s / 3.41 s / 114 MB | 2.52 s / 16 ms / 16 MB | 1.9x faster | 7.1x less |
| 50 processes, 500 ms model | 10.86 s / 142.06 s / 5707 MB | 2.56 s / 650 ms / 797 MB | 4.2x faster | 7.2x less |

With a model that takes 500 ms per call, the wall-time gap closes to what the agent adds on top of waiting. In the long
standalone runs, most of Python's time is the OpenAI client library preparing the whole history for every call (most of
a profile of the 200-turn run). With the model inside the process, the same 800 turns take Python about 11 s (table below).

## Python package (preview)

The model is inside the Python process and only the run itself is timed.

| case | Python: wall / CPU / peak RSS | Blood: wall / CPU / peak RSS | wall | memory |
|---|---|---|---|---|
| 50 tool turns | 296 ms / 290 ms / 93 MB | 208 ms / 137 ms / 105 MB | 1.4x faster | 1.1x more |
| 200 tool turns | 1.61 s / 1.60 s / 94 MB | 1.04 s / 669 ms / 111 MB | 1.5x faster | 1.2x more |
| 800 tool turns | 11.03 s / 11.00 s / 96 MB | 7.16 s / 4.34 s / 128 MB | 1.5x faster | 1.3x more |
| 200 tool turns in a thread | 1.57 s / 1.60 s / 98 MB | 1.76 s / 1.20 s / 139 MB | 1.1x slower | 1.4x more |
| 1000 tool turns | 13.52 s / 13.53 s / 97 MB | 10.23 s / 6.06 s / 135 MB | 1.3x faster | 1.4x more |
| 600 tool turns, values stream | 5.45 s / 5.47 s / 96 MB | 5.45 s / 3.56 s / 126 MB | 1.0x slower | 1.3x more |

It is still slower than plain Python for: 200 tool turns in a thread. It also uses more memory, because Python and Blood are both running.

## Run them

```sh
scripts/setup.sh && conformance/setup.sh
export PATH="$HOME/.blood/bin:$PATH"
blood build --release
bench/run.py --save mine
```
