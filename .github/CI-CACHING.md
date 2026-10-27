# CI caches

With caching enabled, self-hosted runners keep reusable data in
`$HOME/.cache/maze-actions`, separately for each runner account:

| Directory | Contents | Budget |
| --- | --- | --- |
| `uv` | uv package data | 2 GiB |
| `downloads` | Checksum-addressed analyzer archives and JARs | 1 GiB |
| `builds` | Compiled Java helper and AutoOAS outputs | 512 MiB |

These directories survive job cleanup and source checkout changes. A missing
download is fetched and checksum-verified; a missing compiled entry is rebuilt.
Warm self-hosted jobs do not download these caches from GitHub. Hosted runners
retain the GitHub cache path for packages and analyzer downloads.

`scripts/ci_cache.py configure` selects directories and writes the workflow
outputs/environment. Quality CI uses the same configuration as the consumer
action, so `make setup` also caches analyzer downloads and compilation.
`scripts/setup_tools.py` accepts explicit `--download-cache` and `--build-cache`
paths or their `MAZE_DOWNLOAD_CACHE` and `MAZE_BUILD_CACHE` environment defaults.
The action's `cache: false` setting selects temporary data without persistent
download/build caching or remote cache transfers.

Compiled entries identify the helper sources or pinned AutoOAS archive, full
toolchain lock, JDK version, platform, installation profile, and installer/cache
implementation. Every restored file is checked against its stored digest;
corrupt or linked output is rebuilt. Fresh installation metadata binds outputs
to the current checkout and JVM. Python virtual environments, test outcomes,
and analysis reports are not restored as compiled artifacts.

At job setup, download/build entries older than 30 days or exceeding their
budget are removed oldest first. Before dependency installation, an oversized
uv cache is pruned using uv's own commands, then cleared if still above budget.
An invocation can add data after pruning; the next job reapplies the limits.
Cache deletion affects speed rather than analysis correctness.

MAZE quality and consumer checks run on pull requests and pushes to `main`.
Updating an open feature PR therefore executes each suite once rather than
scheduling a second suite for the same feature-branch push.
