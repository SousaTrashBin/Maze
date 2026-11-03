# Analyze a source checkout

Run `uv run --locked --no-sync python -m orchestrator.pipeline run --target /checkout --output /tmp/maze-reports` after `make setup`. Use a fresh output directory outside candidate and baseline source trees.

MAZE captures source contents once and reads static Maven/Gradle declarations for application ownership and project-local source dependencies. It does not execute build files, fetch target dependencies, compile targets or generate missing target interfaces.

A single unambiguous deployment may enrich the source facts. Use `--deployment-context` to select reviewed local configuration explicitly when alternatives exist. Missing configuration or generated interfaces remain coverage gaps rather than invented provider routes.

Use `--baseline /existing/baseline-checkout` for independent evolution analysis. No baseline fetching or scenario matching is performed. JSON retains all coverage; `--require-complete-coverage` enforces gaps and skips. Default policy fails on logical errors and operational incompleteness. `--policy-mode report` suppresses only application-finding enforcement.

Reports are `report.json`, `report.txt` and `summary.md`. The original checkout is never modified; temporary captured source copies are released before pillar analysis.
