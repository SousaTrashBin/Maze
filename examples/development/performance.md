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
MAZE_SEMGREP_JOBS=1 \
  uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /tmp/maze-output
```

Analysis defaults to at most four analyzer workers, bounded by the process's
available CPU count. Set `MAZE_ANALYZER_WORKERS=1` for serial execution or a smaller
memory budget; an explicit positive value overrides the default. Semgrep's job
count remains independently controlled by `MAZE_SEMGREP_JOBS`.

Both concurrency settings require positive integers. JavaParser and AutoOAS
group service jobs into at most one JVM per worker for each phase. Each job
builds its own source model, and results merge in service inventory order.
Semgrep overlaps Java extraction, and topology overlaps provider extraction,
within the same analyzer process budget. One worker runs the phases serially.
Semgrep scans the hardcoded endpoint and database rules together and retains
separate findings.

A JVM batch has a deadline equal to the sum of its service job budgets. A
stalled job can therefore take longer to time out than an individual process.
A failed or incomplete batch fails the extraction, and cancellation reaps its
workers. Tool timing records describe processes, including their full batches.

Use `--view debug` to save performance diagnostics automatically under
`<output>/performance/<pid>.jsonl`. Set `MAZE_TIMINGS_DIR` to select a different
directory or enable timings in any view; it takes precedence over the debug
directory and must be outside candidate/baseline sources.

Records include capture/materialization, discovery/deployment, Semgrep, Java,
REST, configuration/routing, resilience, providers, topology, databases, protobuf,
fingerprints, source/tool verification, overall ingestion and logical analysis.
Baselines have an additional enclosing phase. Individual tool calls and validators
retain their own records. Each record has a monotonic start time, elapsed and tool
queue seconds, status and PID. These cover ingestion and analysis; report rendering
and publication are outside these phase timings. Nested and parallel timings
overlap; do not sum them as independent wall time. Tool queue time excludes waiting
to enter the service worker pool.

Diagnostics omit analyzer arguments/source text and do not enter report identities
or change JSON results. They remain separate from `report.json`, `report.txt` and
`summary.md`. Logging errors cannot replace a pending analysis failure/cancellation;
a logging error after successful work still fails the invocation explicitly.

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
