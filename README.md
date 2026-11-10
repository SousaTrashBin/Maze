<p align="center"><img src="assets/maze-banner.svg" alt="MAZE" width="960"></p>

MAZE detects microservice smells and bounded cross-service contract disagreements from source, configuration, deployment declarations and API contracts. Its source adapters support Java Spring Boot and Quarkus; unsupported patterns remain explicit coverage gaps.

MAZE captures inputs once, builds a shared application model, runs logical/security/energy pillars and publishes one CI result. It never builds, generates code for, starts, or calls target applications. Security and energy remain **NOT_IMPLEMENTED**, with null metrics.

## Run

Install Python 3.13+, uv and JDK 21+, then run:

```bash
make setup
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application --output /path/outside/application/reports
```

Setup compiles MAZE's own analyzer helper. Target build scripts and dependencies are never executed. Semgrep, JavaParser, Code2DFD and AutoOAS extract source facts; oasdiff and Buf compare captured contracts.

Use a fresh output directory outside both candidate and baseline sources.

The command writes `report.json`, `report.txt` and `summary.md`. JSON retains the complete results, coverage, three pillar reports and decision. Use `--view overview|detailed|debug` to select presentation detail. `--no-color` disables terminal colors.

All thirteen core logical checks run by default: hardcoded endpoints, bounded direct-client resilience, shared persistence/libraries, API versioning, REST/gRPC compatibility, provider documentation drift, OpenAPI evolution, cycles, message chains, hubs and chatty loop calls. `--include-supporting-checks` adds eight supporting checks, including bounded CI, gateway, selected-container health and MARS-inspired Java service-size review. These are bounded static observations, not proof of runtime correctness or energy efficiency.

The [supporting declaration and size checks](examples/integrations/README.md#supporting-declaration-and-size-checks) report bounded review evidence. Missing local CI/gateway declarations and absent or disabled selected-container health declarations are warnings, not proof of architectural or runtime failure. Java size candidates require a complete measured population and expose their inputs and fixed thresholds.

Optional inputs and policy:

- `--baseline PATH`: independently capture an existing baseline checkout for evolution checks.
- `--deployment-context PATH`: select one source-local deployment context. Unambiguous declarations may enrich source analysis automatically; alternative deployments are never merged silently.
- `--chain-length N`, `--hub-degree N`: graph thresholds (defaults 4 and 5).
- `--require-complete-coverage`: also reject recorded gaps and skipped checks.
- `--policy-mode report`: publish blocked decisions without failing for application findings. Operational failures still fail. Enforcement is the default.

Logical errors and incomplete analysis fail CI; warnings alone do not. Unimplemented future pillars are never counted as successful analysis.

## CI and development

The root [GitHub Action](examples/reporting/github-action.md) uses the same command and defaults. Supply `baseline-path` for an already checked-out baseline. Reports are uploaded even when analysis fails.

```bash
make check
```

The quality gate runs Ruff, mypy, unit/integration/E2E tests and actionlint. Install actionlint separately (`brew install actionlint` on macOS). Integration tests use actual source analyzers and isolated fixtures.

[Development ownership](examples/development/README.md), [reporting](examples/reporting/README.md) and [analyzers/static evaluation](examples/integrations/README.md) describe extension points. Dynamic ground-truth evaluation belongs outside this repository.

This is a breaking simplification: native CLI, prepared-bundle replay, scenario matrices, extraction variants, target build/classpath/generator inputs, remote configuration materialization and runtime pilots have been removed. Existing reports remain historical evidence; regenerate results using the single run command.
