<p align="center"><img src="assets/maze-banner.svg" alt="MAZE" width="960"></p>

MAZE detects microservice smells and bounded cross-service contract disagreements from source, configuration, deployment declarations and API contracts. Its source adapters support Java Spring Boot and Quarkus; unsupported patterns remain explicit coverage gaps.

MAZE captures inputs once, builds a shared application model, runs logical/security/energy pillars and publishes one CI result. It never builds, generates code for, starts, or calls target applications. Security and energy remain **NOT_IMPLEMENTED**, with null metrics.

## Run

Install Python 3.13+, uv and JDK 21+, then run:

```bash
make setup
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/application
```

Setup compiles MAZE's own analyzer helper. Target build scripts and dependencies are never executed. Semgrep, JavaParser, Code2DFD and AutoOAS extract source facts; oasdiff and Buf compare captured contracts.

Capture supports UTF-8 and legacy ISO-8859-1 `.properties` text while fingerprinting the original bytes. Recognized binary documents, JKS keystores, BSON dumps and editor swaps are excluded from source analysis. Other unreadable source inputs remain explicit failures.

Without `--output`, MAZE creates a unique `maze-reports-*` directory in system temporary storage and prints its location. Reports remain after MAZE exits, but the operating system may clean them up. For permanent storage, pass `--output /path/to/reports`; that directory must be fresh and outside both candidate and baseline sources. Existing completed reports are never overwritten.

The command writes `report.json`, `report.txt` and `summary.md`. JSON retains the complete results, coverage, three pillar reports and decision. Use `--view overview|detailed|debug` to select presentation detail. `--no-color` disables terminal colors.

Analysis uses up to four analyzer workers, bounded by available CPUs; `MAZE_ANALYZER_WORKERS=1` selects serial execution. `--view debug` also saves step and tool timings under the report directory's `performance/` folder. See [performance diagnostics](examples/development/performance.md) for timing controls and measurement limits.

All 21 logical checks run by default. They cover cross-service contracts and communication, graph and shared-resource evidence, OpenAPI/protobuf/JSON validation and layering review, CI/gateway/health declarations, and MARS-inspired Java relative-size candidates. There is no check-selection switch. These are bounded static observations, not proof of runtime correctness or energy efficiency.

The [declaration and size checks](examples/integrations/README.md#supporting-declaration-and-size-checks) report bounded review evidence. Missing local CI/gateway declarations and absent or disabled selected-container health declarations are warnings, not proof of architectural or runtime failure. Java size candidates require a complete measured population and expose their inputs and fixed thresholds.

REST method comparison covers RestTemplate, OpenFeign, injected Quarkus REST clients, and source-qualified Spring RestClient/WebClient request chains. For fluent clients, MAZE compares GET, POST, PUT, PATCH and DELETE from complete literal URLs or identifiable URI template segments. RestClient requires a response terminal after `retrieve()` or a direct `exchange()` call. WebClient evidence describes a request declaration; subscription remains unverified.

Spring HTTP Service Interfaces are compared when explicit `@ImportHttpServices` class registrations have a configured group base URL, or a source-visible `HttpServiceProxyFactory` binds an interface to a known client. Runtime URL/method overrides, custom builders, inherited HTTP Service mappings and package scanning retain coverage gaps. These additions compare methods and routes while payload conversion remains unresolved.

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
