# MAZE — Microservices Analysis with Zero Execution

> Research prototype developed at LASIGE, Universidade de Lisboa  
> Part of the thesis: *Zero-Execution Logical Validation and Energy Estimation of Microservices using CI/CD*

## Overview

Schema mismatches, dependency cycles, and shared infrastructure issues in microservice architectures are typically only detectable after full application startup. **MAZE** proposes a paradigm shift: static, zero-execution validation of cross-service correctness integrated directly into CI/CD pipelines.

It performs structural and semantic analysis of source code using `semgrep` for AST-based scans and `networkx` for service topology analysis — without executing the application.

**Supported:** Spring Boot (Maven), Quarkus (Maven) · **Language:** Java

---

## Implemented Validators

### Contract Analysis

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| API Versioning | Flags REST endpoints missing URL versioning (e.g. `/api/v1/`) | Yes | Yes |
| OpenAPI Schema | Checks that web-facing services declare an OpenAPI/Swagger generator dependency | Yes | Yes |
| OpenAPI Diff | Checks existing OpenAPI 3 JSON/YAML specs against a baseline (partial compatibility coverage) | Yes | Partial |
| JSON Schema Validation | Detects endpoints accepting JSON payloads without structural validation (`@Valid`, JSR-380) | Yes | Yes |
| gRPC Schema | Checks proto2/proto3/edition declarations, namespaces, and Java options in Java modules | Yes | Yes |
| CRUDy Service | Flags controllers injecting repositories without a detected service/use-case field | Yes | Yes |

### Graph Analysis

Builds a directed service topology graph once via `semgrep` extraction and caches it across all graph validators.

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| Cyclic Dependency | Detects cyclic call chains (e.g. A → B → A) using `nx.simple_cycles` | Yes | Yes |
| Message Chains | Flags static dependency paths reaching a configured depth; runtime synchrony is unknown | Yes | Yes |
| Hub-like Dependency | Identifies services with excessive in/out-degree (God Services, bottlenecks) | Yes | Yes |

Supported dependency extraction patterns: `@FeignClient` (including literal URLs), Spring `RestTemplate`, literal `WebClient` URLs, and Quarkus `@RegisterRestClient` (`configKey`, `baseUri`). Default local configuration placeholders and application-name aliases are resolved when unambiguous. Unresolved calls are reported as a coverage limitation.

### Infrastructure Analysis

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| Hardcoded Endpoints | Scans Java, YAML, and `.properties` files for hardcoded IPs or `localhost` references | Yes | Yes |
| Shared Persistency | Detects multiple services sharing the same database schema via connection string parsing | Yes | Yes |
| Shared Libraries | Detects internal Maven modules shared across multiple services, causing tight coupling | Yes | Yes |

### Not Yet Implemented

The architecture defines three top-level analysis pillars. Only **Logical Analysis** is currently implemented.

| Pillar | Status |
|---|---|
| Logical Analysis (Graph, Contract, Infra) | Implemented — see validators above |
| Energy Analysis | Not yet implemented |
| Security Analysis | Not yet implemented |

**Energy Analysis** — The thesis objective of statically estimating energy consumption from AST and API usage patterns without execution. Planned to infer energy cost changes directly from call graphs and Android/Java API usage profiles.

**Security Analysis** — Static detection of security flaws in microservice source code, analogous to the MobSF approach but targeting cross-service interactions.

---

## Installation

Requires Python 3.13+ and [`uv`](https://github.com/astral-sh/uv) (recommended).

```bash
uv pip install .
# or: pip install .
```

Dependencies (`semgrep`, `networkx`, `xmltodict`, `pyyaml`) are installed automatically.

---

## Usage

```bash
python main.py --target /path/to/project [OPTIONS]
```

| Flag | Short | Description |
|---|---|---|
| `--target` | `-t` | **(Required)** Root directory of the project to scan |
| `--all` | `-a` | Run all validators |
| `--infra` | `-i` | Run infrastructure validators only |
| `--contract` | `-c` | Run contract validators only |
| `--graph` | `-g` | Run graph topology validators only |
| `--baseline` | `-b` | Path to baseline OpenAPI specs for contract diffing |
| `--generate-openapi` | | Deprecated; rejected to preserve zero execution |
| `--chain-length` | | Minimum suspicious path length in services (default 4) |
| `--hub-degree` | | Minimum suspicious in/out degree (default 5) |
| `--no-color` | | Disable coloured output (auto-disabled in CI environments) |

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

MAZE does not execute application code or Maven lifecycle hooks. Supply checked-in or separately produced OpenAPI specifications. Without `--baseline`, contract diffing is explicitly skipped. Invalid specs, missing baseline directories, Semgrep failures, and incomplete scans fail CI; warnings alone do not.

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
global color state. Add CLI validators in `orchestrator/cli/registry.py`.

Install development dependencies with `uv sync --group dev`. Formatting and lint checks:

```bash
uv run ruff check main.py orchestrator tests
uv run ruff format --check main.py orchestrator tests
```

## Testing

Run all eight tests from the repository root with one command:

```bash
uv run python -m unittest discover -v
```

With an activated environment, `python -m unittest discover -v` also works. No special
filename pattern or custom runner is required.

| Layer | Tests | What runs |
|---|---:|---|
| Unit | 4 | Result/report invariants, database identity, service resolution and runner failure/cancellation behavior |
| Integration | 2 | OpenAPI YAML/reference compatibility on disk and real Semgrep topology extraction/cache reuse |
| E2E | 2 | A fresh CLI process scanning all analysis groups, with passing and failing repository scenarios |

The integration and E2E tests require the installed Semgrep dependency. Missing tools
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

See [pipeline architecture and CLI](docs/pipeline.md) for shared extraction, parallel
analysis pillars, affected-service scope, baseline checks, and unified decision reports.

```bash
uv run python -m orchestrator.pipeline run --target services --output reports
```
