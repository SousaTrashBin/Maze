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

Capture supports UTF-8 and legacy ISO-8859-1 `.properties` text while fingerprinting the original bytes. Recognized binary documents, JKS keystores, BSON dumps and editor swaps are excluded from source analysis. Unreadable files that an analyzer reads remain explicit failures; other undecodable assets (web assets, broker or database state) and Swagger/OpenAPI 2 documents are reported as coverage gaps, and archives are skipped.

Without `--output`, MAZE creates a unique `maze-reports-*` directory in system temporary storage and prints its location. Reports remain after MAZE exits, but the operating system may clean them up. For permanent storage, pass `--output /path/to/reports`; that directory must be fresh and outside both candidate and baseline sources. Existing completed reports are never overwritten.

The command writes `report.json`, `report.txt` and `summary.md`. JSON retains the complete results, coverage, three pillar reports and decision. Use `--view overview|detailed|debug` to select presentation detail. `--no-color` disables terminal colors.

Analysis uses up to four analyzer workers, bounded by available CPUs; `MAZE_ANALYZER_WORKERS=1` selects serial execution. `--view debug` also saves step and tool timings under the report directory's `performance/` folder. See [performance diagnostics](examples/development/performance.md) for timing controls and measurement limits.

All 28 logical checks run by default. They cover cross-service contracts and communication, graph and shared-resource evidence, OpenAPI/protobuf/JSON validation and layering review, CI/gateway/health declarations, informational bounded file-logging and Prometheus scrape declarations, MARS-inspired Java relative-size candidates, and review candidates for further MSANose/MARS catalog smells (ESB usage, too many standards, wrong cuts, service intimacy, manual configuration, multiple instances per host). There is no check-selection switch. These are bounded static observations, not proof of runtime correctness or energy efficiency.

For qualified Java Quarkus gRPC clients, MAZE compares observed calls with the
selected local provider's declared operations. Ambiguous source roles or
configuration retain replica comparisons and coverage limits. Buf payload and
baseline compatibility comparisons are separate.


JSON-body warnings report missing cascaded-validation annotations; manual guards and useful DTO constraints are not inferred. Scalar-collection guidance calls out element and size constraints separately. OpenAPI-tooling absence applies to application modules: proven libraries are excluded, while unresolved ownership retains a qualified observation and coverage gap. Conditional REST method candidates at the same known call site are grouped in the overview; JSON and detailed evidence retain every alternative.

Input selection is specific to each analyzer. Captured paths and Maven evidence are reused within a run, JavaParser jobs with no owned Java sources are omitted, and Code2DFD reuses a per-extraction path/text inventory. Unsupported-language ownership and coverage, shared-source resolution and configuration/deployment evidence remain available. No inventory is reused between runs.

The [declaration and size checks](examples/integrations/README.md#supporting-declaration-and-size-checks) report bounded review evidence. Missing local CI/gateway declarations and absent or disabled selected-container health declarations are warnings, not proof of architectural or runtime failure. Java size candidates require a complete measured population and expose their inputs and fixed thresholds.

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
