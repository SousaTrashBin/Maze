# Test and analysis timing

Use isolated module workers for integration and E2E tests:

```bash
make check TEST_WORKERS=4
```

The default is one worker; unit tests stay serial. The launcher preserves
fixtures, inventory, failures, skips and cancellation. Counts/per-test durations
are saved under `.cache/maze-tests/`; `TEST_TIMINGS_DIR` selects another location.
Later runs schedule slower modules first. Keep mutable fixtures/output isolated.
Parallel test workers set `MAZE_ANALYZER_WORKERS=1` and `MAZE_SEMGREP_JOBS=1` in
their children to avoid multiplying concurrency. Quality CI selects test workers
through `MAZE_TEST_WORKERS` (default 4), not a recommendation for every host.

## Application analysis

Use a fresh output directory outside candidate and baseline sources:

```bash
MAZE_ANALYZER_WORKERS=4 MAZE_SEMGREP_JOBS=1 \
  uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /tmp/maze-output
```

Both concurrency settings require positive integers. The invocation shares its
analyzer process budget; Java/provider extraction merges results in service
inventory order. Semgrep batches hardcoded-endpoint/database rules, retaining
separate findings. Worker counts must preserve source/tool identities, findings,
coverage and the decision. They never enable target builds or execution.

Set `MAZE_TIMINGS_DIR` outside candidate/baseline sources to record tool, queue,
validator and pipeline durations in JSONL files. Diagnostics omit analyzer
arguments/source text and do not enter report identities. Nested timings overlap;
do not sum them as independent wall time. They are separate from `report.json`,
`report.txt` and `summary.md`.

## Compare measurements

Record source/tool revisions, dirty state, host resources, settings, cache state
and repeated measurements. Separate setup, analysis, artifact writing and GitHub
queue time. Compare complete test inventories/static report outcomes before
accepting timing differences. Failed or partial runs cannot establish a speedup;
local measurements do not establish results on another host. There is no shipped
performance measurement script or dedicated performance workflow. Dated research
measurements remain historical evidence.

For WSL, keep Linux-command inputs/caches on the Linux filesystem and measure on
the actual host. See [Microsoft's filesystem guidance](https://learn.microsoft.com/en-us/windows/wsl/filesystems).
Workers do not automatically remove queueing or contention from other jobs.

## Analyzer caches

`make setup` uses `MAZE_DOWNLOAD_CACHE` when supplied, otherwise
`${XDG_CACHE_HOME:-$HOME/.cache}/maze-downloads`. Downloads remain checksum-verified.
Analyzer installations are workspace-local; compiled caches contain MAZE's own
analyzers, not target outputs. See [CI cache controls](../../.github/CI-CACHING.md).
Measure restore/upload costs separately. Cache hits do not waive source/tool
identity, error or cancellation checks.
