# GitHub Action

## Ready-made workflow

`check.yml` needs no settings; the [README](../README.md#use-in-github-actions) shows the file to
copy. It checks out your project, and on pull requests also its base branch. It accepts `target`
(default `.`) and `policy-mode` (default `report`).

## Your own workflow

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

The Action installs pinned analyzers, scans the source and uploads `report.json`, `report.txt` and
`summary.md`. It never builds or runs the application.

Logical errors and incomplete analysis fail the job; warnings do not. With `policy-mode: report`,
findings do not fail the job. Incomplete analysis always fails, and `require-complete-coverage: true`
also fails on gaps and skipped checks in either policy mode. Available reports are published even
when analysis fails.

| Input | Default | Purpose |
| --- | --- | --- |
| `target` | `.` | Application directory relative to the workspace |
| `baseline-path` | empty | Existing baseline directory relative to the workspace |
| `energy-calibration` | empty | Existing benchmark calibration profile relative to the workspace |
| `deployment-context` | empty | One selected context relative to the target, with the same relative path in the baseline |
| `view` | `overview` | `overview`, `detailed` or `debug` |
| `chain-length` | `4` | Minimum dependency-chain threshold, at least 2 |
| `hub-degree` | `5` | Hub threshold, at least 1 |
| `require-complete-coverage` | `false` | Fail on logical coverage gaps and skips in either policy mode |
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

MAZE does not fetch the baseline itself. It captures both folders separately.

## Outputs

| Output | Meaning |
| --- | --- |
| `reports-path` | Folder with the reports |
| `artifact-id` | Uploaded report artifact |
| `source-revision` | Git revision or `unavailable` |
| `analysis-complete` | Whether logical analysis completed |
| `coverage-complete` | Whether the logical checks had no gaps or skips |
| `gate-allowed` | Whether the CI decision allows the change |

These results are separate: a completed analysis can have partial coverage or block the change.
Energy is advisory and security is `NOT_IMPLEMENTED`. See [Reports](reports.md).
