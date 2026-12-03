# Architecture

MAZE captures a checkout once and finalizes an `ApplicationModel` before running checks. Validators and report renderers must work after the original and temporary captured directories are unavailable.

| Package | Responsibility |
| --- | --- |
| core/capture | Input capture, content identity and temporary materialization |
| core/discovery | Static service, module, configuration and deployment parsing |
| core/java, communication, contracts, persistence | Typed facts and source analyzers |
| core/energy, energy_analysis | Static per-request work profiles, calibration and baseline comparisons |
| core/analysis | Model-only validator interface, registry helpers, settings and runner |
| logical_analysis | Logical validators consuming the application model |
| pipeline/ingestion | Source extraction and immutable model assembly |
| pipeline | Three pillar reports, typed decision and single run command |
| reporting | Shared terminal/Markdown presentation and retained source evidence |
| energy-test | Measures a running application and fits calibration profiles; never used by a scan |
| evaluation/static | Fixed-stack labeled finding and topology evaluation |

Add facts to the existing application model and populate them during ingestion. Add checks to the logical registry and independent expected-check inventory. Keep errors, cancellation and coverage explicit. Parse untyped dictionaries only at external boundaries; internal results remain typed.

Do not compile the target, resolve its dependencies, generate its code or call its endpoints.

## Model rules

- The [ApplicationModel](../orchestrator/core/application.py) is immutable. Checks and renderers
  never read files or the host environment.
- Keep declared contracts separate from contracts derived from source.
- Deployment, storage and unqualified relationships do not automatically become service calls.
- A clean check must not hide failed ingestion or a coverage gap.
- Hashes and revisions identify inputs; they do not mean the analysis was complete.

Tests should check source facts and visible findings. See [CONTRIBUTING](../CONTRIBUTING.md) for
setup and checks.
