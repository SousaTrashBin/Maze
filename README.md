# MAZE — Microservices Analysis with Zero Execution

> Research prototype developed at LASIGE, Universidade de Lisboa  
> Part of the thesis: *Zero-Execution Logical Validation and Energy Estimation of Microservices using CI/CD*

## Overview

**MAZE** detects bounded microservice smells from source and existing configuration without starting target applications. Core checks compare cross-service contracts; optional supporting checks inspect local declarations. CI/CD receives findings and explicit coverage limits; a clean scan does not prove complete cross-service correctness.

It performs structural and semantic analysis of source code using `semgrep` for AST-based scans and `networkx` for service topology analysis — without executing the application.

**Supported:** Spring Boot (Maven), Quarkus (Maven) · **Language:** Java

---

## Implemented Validators

### Contract Analysis

API versioning, REST/gRPC compatibility and OpenAPI baseline comparison run by
default. `--include-supporting-checks` adds only local declaration/tooling checks.
Request values, nested DTOs, custom serialization and gRPC source bindings remain bounded or unsupported.

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| API Versioning | Flags API declarations lacking recognized URI, header or media-type versioning | Yes | Yes |
| OpenAPI Tooling Declaration | Checks that web-facing services declare an OpenAPI/Swagger generator dependency | Yes | Yes |
| OpenAPI Diff | Checks existing OpenAPI 3 JSON/YAML specs against a baseline (partial compatibility coverage) | Yes | Partial |
| JSON Body Validation Annotations | Flags complex JSON body parameters without declared `@Valid`/`@Validated` | Yes | Yes |
| Protobuf Declaration Hygiene | Checks proto2/proto3/edition declarations, namespaces, and Java options in Java modules | Yes | Yes |
| Controller Layering Candidates | Flags controllers injecting repositories without a detected service/use-case field | Yes | Yes |
| REST Compatibility | Matches supported consumer operations and bounded request/response shapes to existing producer contracts | Bounded | Bounded |
| gRPC Compatibility | Compares replicated RPC schemas and baseline descriptors; source client/server roles are unknown | Bounded | Bounded |

### Graph Analysis

Builds and shares a directed graph of possible dependencies from Semgrep and declaration-owned Java facts.

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| Cyclic Dependency | Detects cyclic call chains (e.g. A → B → A) using `nx.simple_cycles` | Yes | Yes |
| Message Chains | Flags static dependency paths reaching a configured depth; runtime synchrony is unknown | Yes | Yes |
| Hub-like Dependency | Flags high incoming/outgoing dependency counts; responsibilities and bottlenecks are unknown | Yes | Yes |

Supported dependency extraction patterns: `@FeignClient` (including literal URLs), Spring `RestTemplate`, literal `WebClient` URLs, and Quarkus `@RegisterRestClient` (`configKey`, `baseUri`). Default local configuration placeholders and application-name aliases are resolved when unambiguous. Unresolved calls are reported as a coverage limitation.

Supported Spring Kafka and Quarkus reactive messaging declarations also contribute
possible dependencies when explicit broker/topic configuration matches. Custom
factories, unresolved peers and other messaging systems retain coverage gaps;
delivery, consumer-group routing and messaging payload compatibility are not inferred.

### Service identity convention

Use a consistent service name across its folder, application configuration, Compose
entry and client destination. Lowercase names with hyphens are recommended for new
services; existing underscore and CamelCase spellings are supported. For local-name
lookup, `payment_service`, `PaymentService` and `payment-service` all use the key
`paymentservice`. Original service IDs remain in findings, graph nodes and artifacts. This normalizes
lookup values; source declarations and configuration property keys are not rewritten.

| Where | Convention |
| --- | --- |
| Service folder and `spring.application.name` / `quarkus.application.name` | Use the same logical service name; case, underscores and hyphens may vary |
| Compose service aliases, literal URL hosts, Feign names and Quarkus configured destinations | Match a discovered local service or a known application/Compose alias |
| Generated contract filename prefix, such as `PaymentService_openapi.json` | Uses the same resolver and collision rules as HTTP destinations |
| Explicit `maze-contracts.json` ownership keys | Use the exact discovered service ID |
| Java classes/variables, routes, query parameters, Kafka topics and broker addresses | Keep their own naming rules; they do not establish service identity |

Normalized aliases must identify one service. When two owners share a lookup key,
even an exact spelling stays ambiguous. External Compose services remain excluded
from local dependency inference. Domains, paths and unresolved expressions are not
flattened into local names. Suffix matching remains a conservative fallback after
full alias matching. The convention does not resolve dynamic wiring or establish
which calls execute. Regenerate saved preparation after these resolver changes.

### Infrastructure Analysis

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| Hardcoded Endpoints | Scans Java, YAML, and `.properties` files for hardcoded IPs or `localhost` references | Yes | Yes |
| Shared Persistency | Detects multiple services sharing the same database schema via connection string parsing | Yes | Yes |
| Shared Libraries | Flags repository-local Maven artifacts shared across modules for coupling review | Yes | Yes |

### Not Yet Implemented

The architecture defines three top-level analysis pillars. Only **Logical Analysis** is currently implemented.

| Pillar | Status |
|---|---|
| Logical Analysis (Graph, Contract, Infra) | Implemented — see validators above |
| Energy Analysis | Not yet implemented |
| Security Analysis | Not yet implemented |

**Energy Analysis** — The thesis objective of statically estimating energy consumption from AST and API usage patterns without execution. Inputs, calibration and the relationship between Android API models and server microservices remain unresolved.

**Security Analysis** — Analyzer, supported targets and policy thresholds remain unresolved; the proposal mentions MobSF in its mobile work plan.

---

## Installation

Requires Python 3.13+, [`uv`](https://github.com/astral-sh/uv), and JDK 17+
(for the MAZE-owned JavaParser helper).

```bash
make setup
```

Setup installs locked Python dependencies and checksum-pinned oasdiff, Buf and
JavaParser tools. Target applications are never built or started. Re-run setup after changes to the
MAZE-owned Java helper.

---

## Usage

```bash
python main.py --target /path/to/project [OPTIONS]
```

| Flag | Short | Description |
|---|---|---|
| `--target` | `-t` | **(Required)** Root directory of the project to scan |
| `--all` | `-a` | Run core logical checks in all groups |
| `--include-supporting-checks` | | Add schema tooling and local controller declaration checks |
| `--infra` | `-i` | Run infrastructure validators only |
| `--contract` | `-c` | Run contract validators only |
| `--graph` | `-g` | Run graph topology validators only |
| `--baseline` | `-b` | Path to baseline OpenAPI specs for contract diffing |
| `--chain-length` | | Minimum suspicious path length in services (default 4) |
| `--hub-degree` | | Minimum suspicious in/out degree (default 5) |
| `--no-color` | | Disable coloured output (auto-disabled in CI environments) |
| `--debug` | | Include coverage details, informational findings and all validator statuses |

### CI/CD Integration

**Basic (GitHub Actions):**
```yaml
- name: Run MAZE static validation
  run: python main.py --target . --all --no-color
```

**With contract diffing:**
```yaml
- name: Checkout main branch specs
  uses: actions/checkout@v4
  with:
    ref: main
    path: main-specs

- name: Run MAZE with contract diff
  run: python main.py --target . --contract --baseline main-specs --no-color
```

---

## Architecture

```
maze/
├── main.py                         # Small async CLI entry point
└── orchestrator/
    ├── cli/                        # Options, validator registry, text reporting
    ├── core/
    │   ├── models.py               # Immutable results, violations, severity/status enums
    │   ├── base_validator.py       # Typed validator interface
    │   ├── runner.py               # Concurrent execution and failure handling
    │   ├── scanner.py              # Semgrep JSON → typed findings
    │   ├── source.py               # Source-line and rule-location helpers
    │   ├── config.py               # Default application configuration
    │   └── maven.py                # Typed local Maven models and inheritance
    ├── rules/                      # Semgrep YAML definitions
    └── logical_analysis/
        ├── contract_analysis/      # Validators, spec repository, compatibility engine
        ├── graph_analysis/         # Topology checks, service resolution and graph cache
        └── infra_analysis/         # Infrastructure validators
```

Validators run concurrently via `asyncio`. `semgrep` is invoked once per rule set and the dependency graph is built once and shared across all graph validators.

## Validation scope and limitations

MAZE does not execute application code or Maven lifecycle hooks. Supply checked-in or separately produced OpenAPI specifications. Local hygiene checks require `--include-supporting-checks`; core contract comparisons run by default and baseline comparisons require `--baseline`. Without a baseline, an enabled comparison is explicitly skipped. Invalid specs, missing baseline directories, Semgrep failures, and incomplete scans fail CI; warnings alone do not.

Severity reflects what the available evidence establishes:

- **ERROR:** a supported REST consumer disagrees with its producer contract, or a baseline change violates the OpenAPI/gRPC compatibility policy. These findings fail CI; they do not prove an observed outage.
- **WARNING:** a structural smell or declaration risk needs review. Cycles, shared databases/libraries, missing version routing or validation annotations, long chains, hubs and loop calls are warnings. gRPC replica differences are also warnings while client/server bindings remain unknown. Warnings alone do not fail CI.
- **Coverage gap:** an input or framework construct cannot be analyzed reliably. Gaps remain separate from findings; `--require-complete-coverage` blocks them. Scanner errors and malformed inputs remain incomplete and fail CI.

A warning may describe a serious architectural risk. Its severity avoids claiming a confirmed contract failure from topology or declarations alone. Text and JSON use the same classification. OpenAPI comparison preserves oasdiff's rule-specific levels, and informational diagnostics remain available in debug output and JSON.

OpenAPI comparison handles removed paths/operations, required request additions, enum direction, response guarantees, type/format changes and local JSON Pointer references. Documentation changes do not fail CI. External references must be bundled locally; advanced schema constraints are warnings requiring review. This is baseline compatibility analysis, not proof that every consumer matches its producer.

Maven checks resolve repository-local parent inheritance and properties. `dependencyManagement` and `pluginManagement` do not activate dependencies or plugins. External parents, BOMs, profiles and transitive artifacts are not fully resolved. Maven modules are not guaranteed to correspond one-to-one with deployed services.

Graph checks use source references rather than runtime traces. Cycles do not prove deadlock; dependency paths do not prove synchrony or energy consumption. Graph extraction cannot fully resolve injected Java variables, dynamic URLs, deployment aliases or profile/environment settings. Cycle and path reporting is capped, and path exploration has a work budget.

Energy estimation and security analysis remain research work. Calibrated energy models, uncertainty bounds, explicit consumer/producer contracts and security rule scope need to be defined before claiming those thesis pillars are implemented.

Run the complete test suite with `uv run python -m unittest discover -v`.

## Python API and development

Every validator implements `async validate(target_dir: str | Path) -> ValidationResult`.
Results and violations are frozen dataclasses; `Severity` and `AnalysisStatus` are enums.
Counts and status are derived rather than stored separately. Coverage notes, skipped
checks and incomplete checks have explicit fields. Dictionary access such as
`result["violations"]` is replaced by `result.violations`; use `result.to_dict()`
when serializing to JSON.

```python
from pathlib import Path

from orchestrator.core.models import AnalysisStatus
from orchestrator.core.runner import run_validators
from orchestrator.logical_analysis.contract_analysis.grpc_schema import GrpcSchemaValidator


async def check_contracts():
    report = await run_validators((GrpcSchemaValidator(),), Path("services"))
    for result in report.results:
        if result.status is AnalysisStatus.INCOMPLETE:
            print(result.failure_reason)
        for violation in result.violations:
            print(violation.severity.value, violation.file, violation.issue)
    return report.exit_code
```

`run_validators` converts ordinary analysis exceptions into incomplete results and
preserves cancellation. Validators can also be called directly, in which case errors
propagate to the caller. `TextReporter` renders the same typed report without changing
global color state. Normal CLI output shows warnings, errors (including scanner
failures), and the summary; `--debug` also shows coverage and all check statuses.
Filtering text does not change report evidence or exit codes. Add CLI validators
in `orchestrator/cli/registry.py`.

Install development dependencies with `make setup` and actionlint separately
(on macOS: `brew install actionlint`). Run all developer checks:

```bash
make check
```

## Testing

Run all tests from the repository root with one command:

```bash
uv run python -m unittest discover -v
```

With an activated environment, `python -m unittest discover -v` also works. No special
filename pattern or custom runner is required.

| Layer | Tests | What runs |
|---|---:|---|
| Unit | 44 | Result/report invariants, normal/debug text presentation, database identity, service resolution, REST extraction, runner failure/cancellation and fail-closed pipeline/runtime evidence policy; evaluation label/count invariants |
| Integration | 46 | Real oasdiff, JavaParser and Buf; REST query/server/response regressions; shared REST/topology extraction, Kafka bindings/cycles/fan-out/ambiguity, declaration-owned version/layering and loop candidates; portable preparation without rescanning; eighteen labeled cross-service cases; portable request facts |
| E2E | 10 | Fresh CLI scans with passing/failing repositories and a runtime plan that makes no endpoint calls; partial evaluation evidence and dataset isolation |

The integration and E2E tests require the installed Semgrep dependency and pinned
analyzer tools from `make setup`. Missing tools
produce a setup error rather than silently skipping these checks. Source and specification
fixtures live in `tests/fixtures`; each test copies them into a temporary directory and
cleans up afterward. The intentionally invalid `src/test` source verifies test exclusion.
The example microservices are never compiled or executed.

To run a single layer:

```bash
uv run python -m unittest discover -s tests/unit -v
uv run python -m unittest discover -s tests/integration -v
uv run python -m unittest discover -s tests/e2e -v
```

## Staged CI pipeline

The staged pipeline shares extraction across analysis pillars and preserves affected-service
scope, baseline checks and unified decision reports. Preparation artifacts now use
schema 13; regenerate artifacts produced by earlier versions.

```bash
uv run python -m orchestrator.pipeline run --target services --output reports
```

Pillar reports use schema 3 and include a stable `check_id` on each logical result.
The gate requires exactly eleven checks for `microservice_core`, or fifteen for
`core_and_supporting_checks`. Missing, duplicate, unknown or out-of-scope checks
block the gate, independently of display names and result ordering. The
[check inventory](orchestrator/core/checks.py) defines the required IDs.
A `check_id` identifies a validator; a finding's `rule_id` identifies its specific rule.

Explicit skips retain their check ID and reason. They satisfy inventory presence,
but `--require-complete-coverage` rejects them. Scanner failures retain their identity
and remain incomplete. Older pillar reports are rejected; regenerate preparation
and reports after upgrading. Preparation artifacts use schema 13; regenerate older artifacts.

Logical reports record versioned `analysis_settings` and a `settings_fingerprint`.
These settings include scope, chain length (default 4) and hub degree (default 5).
The gate checks the recorded settings against its own configuration, including scope;
missing, malformed or mismatched settings block acceptance. Security and energy
placeholders record null settings.

Use the same flags on separate analysis and gate stages:

```bash
uv run python -m orchestrator.pipeline gate --input reports --output decision \
  --expected expected.json --chain-length 6 --hub-degree 8
```

Here `expected.json` maps sample names to expected revisions. The example expects
core scope; add `--include-supporting-checks` to expect the extended scope.
`run` uses its analysis flags as the intended gate configuration automatically.
A gate invocation expects one configuration for all samples. The fingerprint detects
settings inconsistencies; it does not authenticate the report or prove correct execution.

Logical validation also includes bounded REST consumer-to-producer checks and
replicated proto3 contract comparisons. Findings and explicit coverage gaps are
separate in reports. Use `--require-complete-coverage` to block partial logical coverage.

Request comparison supports declared Feign/Quarkus body parameters and explicit JSON
media, scalar shapes and flat records/public scalar fields. It checks client-to-producer
type direction, required bodies and required fields absent from the DTO declaration.
RestTemplate post/put calls retain body type/presence facts; converters and dynamic
media remain unknown. Explicit custom client serializers, unsupported DTO annotations,
composed schemas, generic/nested shapes and ambiguous media preserve coverage gaps.
Runtime field values, nullability and serializer behavior are not guaranteed.
JSON reports identify request findings with `rest.request_compatibility`.

The hand-authored corpus contains eighteen cross-service source-fragment cases:

```bash
uv run python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-evaluation.json
```

Eight expected findings match, five cases are clean and seven retain expected coverage
gaps, with no label mismatches or scanner failures. The command exits 1 for partial
evidence; aggregate precision/recall remain null. Four legacy cases are separate.
These are regression labels, not representative accuracy or runtime ground truth.
Reports include fingerprints, timing, findings and coverage. Sources are scanned from
isolated temporary copies; target applications are never built or executed.

Project documentation and research notes are kept locally under the ignored documentation
directory; they are not distributed through Git. This README records the public usage
and supported boundaries.

## Diagnostic presentation

Terminal findings and saved text/Markdown reports share a message-first layout:

```text
warning: Cyclic service dependency detected; this does not prove a runtime deadlock.
   = path: orders -> payments -> orders
   = rule: graph.cyclic_dependency
   = scope: service topology
```

Findings include relative source locations when available, captured context and
consistently labeled details. Rule IDs appear on a separate line. Normal output
shows warnings, errors and scanner failures; `--debug` adds informational findings,
coverage, capabilities, all check statuses and original tool messages.
Colors respect `--no-color` and `NO_COLOR`. Both CLIs use the same diagnostic style
for usage errors and expected command failures. JSON evidence, severity and failure
exit codes are preserved. gRPC replica comparisons retain explicit direction and
unresolved client/server roles.
