# Test and analysis performance

`make check` keeps serial unittest execution by default. To use four isolated
module workers for integration and E2E tests:

```bash
make check TEST_WORKERS=4
```

Unit tests remain serial. The launcher preserves unittest fixtures, inventory,
failures, skips and expected failures. Worker crashes and inventory mismatches
fail the command; interruption kills workers and their analyzer descendants on
Linux/macOS. Each module's output is printed together when it finishes.
Counts and per-test durations are saved under `.cache/maze-tests/`; subsequent
runs schedule slower modules first. Set `TEST_TIMINGS_DIR` to relocate these files.
Independent modules must use isolated mutable fixtures and output directories.

Parallel test workers set `MAZE_ANALYZER_WORKERS=1` and `MAZE_SEMGREP_JOBS=1` in
their children. This avoids multiplying test concurrency by analyzer concurrency
and Semgrep's internal job count. Worker counts are capped at the CPU count
visible to Python; memory still needs measurement.

For application analysis, independently configure the process budget:

```bash
MAZE_ANALYZER_WORKERS=4 MAZE_SEMGREP_JOBS=1 \
  uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /tmp/maze-output --revision COMMIT
```

Both settings require positive integers. Unset settings preserve the previous
service scheduling and Semgrep job defaults. The invocation shares a limit across
asynchronous analyzer launches. Java parsing and provider generation can process
independent services concurrently and merge results in source inventory order.
Synchronous artifact witness verification remains synchronous. Ingestion runs
the two live Semgrep configurations (hardcoded endpoints and database references)
together, retaining separate rule caches. WebClient topology comes from qualified
Java/REST facts. Full-repository context, source
and tool hashes, coverage, cancellation and policy remain authoritative.

Set `MAZE_TIMINGS_DIR=/tmp/maze-timings` to record tool, queue, validator,
preparation verification and pipeline timings in one JSONL file per process.
The directory must be outside candidate and baseline sources. These optional
diagnostics contain stage names and durations, not analyzer arguments or source
text, and do not enter preparation or pillar schemas. Nested timings overlap;
do not add all durations as if they were independent wall time.

## Reproducible measurements

Run on an otherwise idle machine, with fixed inputs and installed tool versions:

```bash
uv run --locked --no-sync python -m scripts.benchmark_performance \
  --output /tmp/maze-test-measurement --workers 1 2 4 --repeats 3 \
  -- make integration e2e

uv run --locked --no-sync python -m scripts.benchmark_performance \
  --output /tmp/maze-analysis-measurement --workers 1 2 4 --repeats 3 \
  --mode analysis -- uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output '{output}' --revision COMMIT
```

Output roots must be new and outside target sources. `{output}` is replaced with
a fresh directory for every invocation so repeated pipelines cannot consume old
reports. Every configuration gets one warm-up and three measured runs. Failures
remain failures and cannot earn a worker recommendation. The report includes
the revision, dirty state, analyzer/test fingerprints, platform, visible CPUs,
memory/cgroup limits, filesystem, sampled process-tree RSS, aggregate child CPU
time, Linux system swap-page changes and command logs. CPU/RSS observations
include sampling overhead; system swap changes can reflect other workloads.
This measures warm execution, not cold installation or GitHub queue time.

Choose the smallest worker count within 5% of the fastest successful median,
excluding configurations with observed swapping. Compare test inventories and
outcomes, or static report evidence, before accepting a speedup. The goal is at
least 40% lower test-suite wall time against a passing baseline on the same WSL
host; local macOS observations do not establish that result.

The manually dispatched **MAZE performance measurement** workflow runs these
measurements for tests, native analysis or research analysis on the existing
runner and uploads the evidence. It does not run runtime experiments. Normal
quality CI initially uses four test workers and four service analyzer workers;
repository variables `MAZE_TEST_WORKERS` and `MAZE_ANALYZER_WORKERS` override those
values after host measurements. Set both to `1` for serial diagnosis.

## WSL setup

Keep the checkout, `.tools`, uv cache and temporary output on the Linux filesystem.
The observed runner checkout is already under `/home/maze-runner`.
[Microsoft recommends the Linux filesystem for Linux commands](https://learn.microsoft.com/en-us/windows/wsl/filesystems).
Inspect actual CPU/RAM and swap observations before changing
[`.wslconfig` limits](https://learn.microsoft.com/en-us/windows/wsl/wsl-config);
apply restart-dependent settings while the runner is idle. Avoid nested
oversubscription: [Semgrep also uses parallel jobs](https://docs.semgrep.dev/cli-reference).
One runner still executes one GitHub job at a time; parallel test workers improve
job execution but do not remove the queue between separate workflows.

`make setup` honors `MAZE_DOWNLOAD_CACHE` when supplied, otherwise reusing
checksum-verified downloads under `${XDG_CACHE_HOME:-$HOME/.cache}/maze-downloads`.
Analyzer installations remain workspace-local; self-hosted CI can restore
verified compiled outputs through the existing [CI caches](../../.github/CI-CACHING.md).
Measure setup, cache restoration/upload and queue time separately using GitHub
step/job times.
