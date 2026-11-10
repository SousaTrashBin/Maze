# Reports

MAZE publishes one unified result in three files:

`--output` is optional. Omit it to create a unique `maze-reports-*` folder in system temporary storage; MAZE prints the folder's location and keeps it after exit. The operating system may later clean it up. Use `--output PATH` for a permanent location outside candidate/baseline sources; existing completed reports are rejected rather than overwritten.

| File | Contents |
| --- | --- |
| `report.json` | Every finding, check status, coverage gap, pillar status, captured-input identity and CI decision |
| `report.txt` | Terminal presentation at the selected detail level |
| `summary.md` | Markdown presentation at the selected detail level |

Choose `--view overview`, `--view detailed` or `--view debug`. Overview groups related findings and keeps the console compact. Detailed includes source evidence and coverage details. Debug also includes check statuses and retained analyzer diagnostics. Every view uses the same captured evidence and keeps identical JSON and policy outcomes.

Human reports separate contract and correctness concerns, architecture and protection concerns, and destination inventory. Diagnostics show the source observation and a concrete review action. Overview and detailed reports omit stock runtime disclaimers and repeated generic review notes; original diagnostic wording remains in JSON and debug reports. Confidence labels such as “candidate,” “possible” and “declared” remain visible.

Terminal and Markdown overview show every issue group as a diagnostic block with its report-local ID, severity, finding count, source references and review guidance. Contract concerns come first, followed by architecture/protection concerns and destination inventory. Terminal paths wrap at separators without shortening them; Markdown keeps complete paths in code spans. Grouped observations and source locations use explicit remaining counts when more evidence is available in detailed/debug views.

Analyzer failures appear near the run summary. Actual coverage gaps and skipped-check reasons follow the findings in an analysis-limits section. Concise wording removes only recognized stock tails, retaining the problem, source, method/path and other reported facts. Unknown wording and concrete follow-up instructions are preserved. JSON, severities and gate decisions are identical across views.

Markdown summaries distinguish run completion, coverage and the gate decision, and retain explicit pillar statuses and null metrics for unavailable analyzers. Markdown group IDs match the terminal for the same view. IDs are local to that report/view; overview can combine findings that appear as separate groups in detailed/debug views. Detailed/debug keep the full source excerpts and individual findings; overview keeps one representative observation and up to three source locations per group with explicit remaining counts.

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
