# Reports

Each run writes three files:

| File | Contents |
| --- | --- |
| `report.json` | Every finding, check status, coverage gap, pillar status and the CI decision |
| `report.txt` | The terminal report |
| `summary.md` | The same report in Markdown |

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /tmp/maze-reports --view detailed
```

Without `--output`, MAZE creates a `maze-reports-*` folder in temporary storage and prints its
location. An output folder must be outside the target and baseline. MAZE never overwrites a
completed report.

## Views

| View | Shows |
| --- | --- |
| `overview` | Related findings grouped together, with up to three source locations each |
| `detailed` | Individual findings, finding lines or explicit source spans, and coverage details |
| `debug` | Everything in `detailed`, plus check statuses and analyzer diagnostics |

The view changes only `report.txt` and `summary.md`. The JSON and the CI decision stay the same.
Group IDs such as `G001` are local to one report and view.

## CI decision

- Logical errors block by default. Warnings do not.
- Failed or incomplete analysis always returns a failure, even with `--policy-mode report`.
- `--policy-mode report` records the decision without failing on findings.
- `--require-complete-coverage` fails on coverage gaps and skipped checks in both policy modes.

A clean result covers only what was analyzed. Unsupported source, unclear ownership and ambiguous
deployments are listed as coverage gaps. Reports use pattern-based masking for credentials in
source evidence and tool messages.

## Energy and security

The current energy result comes from an earlier experiment. The newer approach is described in
[Energy (planned)](../README.md#energy-planned).

With `--baseline`, MAZE compares the work done per request: requests between services, data
operations and code statements. This result is advisory. It can be incomplete when the baseline
or call traces are missing.

With `--energy-calibration`, a compatible benchmark profile turns those differences into relative
CPU estimates for the benchmark's traffic mix. A profile fitted with metered energy can also
estimate relative energy changes. Check the route coverage and calibration status with each
estimate. If workload requests match no captured route, MAZE reports the unmatched request
count and marks the estimate as partial. Per-service energy percentages come from attribution
of hardware readings. Without a usable profile, MAZE reports work differences and leaves
calibrated metrics null.

Kafka senders and receivers are matched by topic name. Services that use the same topic name on
different brokers are counted as connected.

Security analysis is not available. Its status is `NOT_IMPLEMENTED` with null metrics.

## Example reports

```bash
uv run --locked --no-sync python -m scripts.report_examples --output /tmp/maze-examples
```

This renders test fixtures in every view. See [GitHub Action](github-action.md) for CI usage.
