# Development ownership

MAZE captures a checkout once and finalizes an `ApplicationModel` before running checks. Validators and report renderers must work after the original and temporary captured directories are unavailable.

| Package | Responsibility |
| --- | --- |
| core/capture | Input capture, content identity and temporary materialization |
| core/discovery | Static service, module, configuration and deployment parsing |
| core/java, communication, contracts, persistence | Typed facts and source analyzers |
| core/analysis | Model-only validator interface, registry helpers, settings and runner |
| logical_analysis | Logical validators consuming the application model |
| pipeline/ingestion | Source extraction and immutable model assembly |
| pipeline | Three pillar reports, typed decision and single run command |
| reporting | Shared terminal/Markdown presentation and retained source evidence |
| evaluation/static | Fixed-stack labeled finding and topology evaluation |

Add facts to the existing application model and populate them during ingestion. Add checks to the logical registry and independent expected-check inventory. Keep errors, cancellation and coverage explicit. Parse untyped dictionaries only at external boundaries; internal results remain typed.

Run `make setup` after dependency/helper changes, focused checks during implementation, and `make check` before handoff. Do not introduce target compilation, dependency resolution, code generation or endpoint execution. MAZE's own Java analyzer helper is compiled during setup.

There are no path-based validator compatibility interfaces, prepared-model replay or alternate extraction modes. Tests should exercise source facts and externally observable findings, not retired orchestration mechanics.
