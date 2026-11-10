# Reports

MAZE publishes one unified result in three files:

| File | Contents |
| --- | --- |
| `report.json` | Every finding, check status, coverage gap, pillar status, captured-input identity and CI decision |
| `report.txt` | Terminal presentation at the selected detail level |
| `summary.md` | Markdown presentation at the selected detail level |

Choose `--view overview`, `--view detailed` or `--view debug`. Overview groups related findings and keeps the console compact. Detailed includes source evidence and coverage details. Debug also includes check statuses and retained analyzer diagnostics. Every view uses the same captured evidence and keeps identical JSON and policy outcomes.

Human reports separate contract and correctness concerns, architecture and protection concerns, and destination inventory. Shared review guidance describes what to inspect and what the evidence cannot establish. A missing validation annotation does not prove input is unvalidated; a literal destination may be intentional. Original observations remain available in detailed/debug reports and JSON.

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /tmp/maze-reports --view detailed
```

Errors block CI by default. Warnings ask for review and do not block alone. Failed or incomplete analysis always returns failure. `--policy-mode report` records the same decision while allowing completed scans with findings to return success; it does not hide analyzer or ingestion failures. `--require-complete-coverage` also blocks on recorded logical gaps and skips.

Security and energy currently report `NOT_IMPLEMENTED`, empty findings and null metrics. They are not successful analyses and do not establish security or energy efficiency. The default CI decision concerns the implemented logical detector.

Source locations and excerpts come from the captured input. Rendering does not reopen the target checkout. Configuration secrets are not published. A clean scan applies only to its recorded coverage; unresolved ownership, unsupported source and ambiguous deployment remain visible.

[GitHub Action usage](github-action.md) shows the same command in CI. To regenerate isolated static presentation examples:

```bash
uv run --locked --no-sync python -m scripts.report_examples --output /tmp/maze-examples
```

Each fixture is captured once and rendered in every view. These examples are regression evidence, not dynamic ground truth.
