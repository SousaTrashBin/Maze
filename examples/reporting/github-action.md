# GitHub Action

Check out the application, then invoke MAZE. Pin the Action to a reviewed commit.

```yaml
jobs:
  static-analysis:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - uses: SousaTrashBin/Maze@REVIEWED_COMMIT
        with:
          target: .
          view: overview
```

The Action installs checksum-pinned analyzer tools, captures the selected source, runs the public `python -m orchestrator.pipeline run` command, and publishes `report.json`, `report.txt` and `summary.md`. It does not build, generate or execute application code. Setup may compile MAZE's own analyzer helper.

Enforcement is enabled by default. Logical errors and failed/incomplete analysis fail the job. Warnings alone do not fail it. Set `policy-mode: report` to publish a completed analysis without enforcing logical findings; operational failures still fail. Available diagnostics and reports are published even when analysis fails.

| Input | Default | Purpose |
| --- | --- | --- |
| `target` | `.` | Application directory relative to the workspace |
| `baseline-path` | empty | Existing baseline directory relative to the workspace |
| `energy-calibration` | empty | Existing benchmark calibration profile relative to the workspace |
| `deployment-context` | empty | One selected context relative to the target |
| `view` | `overview` | `overview`, `detailed` or `debug` |
| `chain-length` | `4` | Minimum dependency-chain threshold, at least 2 |
| `hub-degree` | `5` | Hub threshold, at least 1 |
| `require-complete-coverage` | `false` | Block on logical coverage gaps and skips |
| `policy-mode` | `enforce` | `enforce` or `report` |
| `cache` | `true` | Reuse verified analyzer downloads and analyzer compilation |

To compare a pull request with its base, check both out side by side so neither tree contains
the other, and pass the base as `baseline-path`. This example supplies a baseline
only on pull requests. The energy comparison is `INCOMPLETE` without it.

```yaml
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          path: app
          persist-credentials: false
      - if: github.event_name == 'pull_request'
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          path: base
          persist-credentials: false
      - uses: SousaTrashBin/Maze@REVIEWED_COMMIT
        with:
          target: app
          baseline-path: ${{ github.event_name == 'pull_request' && 'base' || '' }}
```

On pull requests this workflow compares the checked-out test merge commit with
the event's base SHA.

Baseline comparison uses a checkout supplied by the calling workflow. MAZE does not fetch revisions or create baseline worktrees. Candidate and baseline inputs are captured separately. Optional deployment input selects one context; alternative deployments are not merged silently.

Outputs are `reports-path`, `artifact-id`, `source-revision`, `analysis-complete`, `coverage-complete` and `gate-allowed`. Completion, coverage and acceptance are separate: a completed analysis may have partial coverage or block the change. Security remains `NOT_IMPLEMENTED` with null metrics. Energy is advisory. Add
`energy-calibration` alongside `baseline-path` to request relative CPU estimates
from a compatible profile. Profiles fitted with metered energy can also estimate
relative energy changes.

[Report details](README.md) explains the views and their coverage limits.

The Action selects the full [logical check inventory](../../orchestrator/core/analysis/checks.py).
Reports explain any checks the scan had to skip. Warnings alone do not fail the job.
