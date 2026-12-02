# Performance and caches

## Settings

| Setting | Default | Effect |
| --- | --- | --- |
| `TEST_WORKERS` | 1 | Parallel integration and end-to-end test modules |
| `TEST_TIMINGS_DIR` | `.cache/maze-tests/` | Where test timings are saved |
| `MAZE_ANALYZER_WORKERS` | up to 4 | Parallel analyzer processes, limited by available CPUs |
| `MAZE_SEMGREP_JOBS` | Semgrep default | Parallel Semgrep jobs |
| `MAZE_TIMINGS_DIR` | none | Save analysis timings in any view |

Worker counts must be positive integers. Use `MAZE_ANALYZER_WORKERS=1` for serial analysis or less
memory. Run tests in parallel with `make check TEST_WORKERS=4`; unit tests always run serially.

## Analysis timings

`--view debug` writes timings to `<output>/performance/<pid>.jsonl`. `MAZE_TIMINGS_DIR` selects
another folder outside the target and baseline. Records contain no source text and do not change
`report.json`.

Timings overlap, so do not add them together. They cover ingestion and analysis, not report
writing. JavaParser and AutoOAS batch service jobs, so a stalled job may take longer to time out.

When comparing runs, use the same host, settings, tool versions and cache state, and repeat them.
Failed or partial runs cannot show a speedup.

## Local caches

`make setup` stores checksum-verified downloads in `MAZE_DOWNLOAD_CACHE`, or
`${XDG_CACHE_HOME:-$HOME/.cache}/maze-downloads`. Compiled caches contain MAZE's own analyzers,
never target output.

## CI caches

GitHub-hosted runners use the GitHub cache for packages and downloads. Self-hosted runners keep
these folders in `$HOME/.cache/maze-actions`:

| Folder | Contents | Limit |
| --- | --- | --- |
| `uv` | Python packages | 2 GiB |
| `downloads` | Analyzer archives and JARs | 1 GiB |
| `builds` | Compiled analyzer helpers | 512 MiB |

At job setup, download and build entries are removed when older than 30 days or over the limit,
oldest first. MAZE's own CI also prunes an oversized uv
cache; the action does not, so its `uv` folder can exceed the limit. Restored build files are
verified, and corrupt entries are rebuilt. Set the action's `cache` input to `false` to disable
persistent caching.
