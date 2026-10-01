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
| OpenAPI Diff | Diffs generated OpenAPI specs against a baseline to detect breaking contract changes | Yes | Partial |
| JSON Schema Validation | Detects endpoints accepting JSON payloads without structural validation (`@Valid`, JSR-380) | Yes | Yes |
| gRPC Schema | Validates `.proto` files for `proto3` syntax, package declaration, and Java package option | Yes | Yes |
| CRUDy Service | Detects services mixing all CRUD operations into one class, violating single responsibility | Yes | Yes |

### Graph Analysis

Builds a directed service topology graph once via `semgrep` extraction and caches it across all graph validators.

| Validator | Description | Spring | Quarkus |
|---|---|:---:|:---:|
| Cyclic Dependency | Detects cyclic call chains (e.g. A → B → A) using `nx.simple_cycles` | Yes | Yes |
| Message Chains | Flags synchronous call chains exceeding a configurable depth using `nx.all_simple_paths` | Yes | Yes |
| Hub-like Dependency | Identifies services with excessive in/out-degree (God Services, bottlenecks) | Yes | Yes |

Supported dependency extraction patterns: `@FeignClient`, Spring `RestTemplate`, Quarkus `@RegisterRestClient` (`configKey`, `baseUri`).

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

Dependencies (`semgrep`, `networkx`, `xmltodict`, `sqlalchemy`, `deepdiff`) are installed automatically.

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
| `--generate-openapi` | | Auto-generate OpenAPI specs via Maven before diffing |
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
  run: python main.py --target . --contract --baseline main-specs --generate-openapi --no-color
```

---

## Architecture

```
maze/
├── main.py                          # CLI entry point
└── orchestrator/
    ├── core/base_validator.py       # Abstract base validator
    ├── rules/                       # Semgrep YAML rule definitions
    └── logical_analysis/
        ├── contract_analysis/       # Contract validators
        ├── graph_analysis/          # Topology graph validators (networkx)
        └── infra_analysis/          # Infrastructure validators
```

Validators run concurrently via `asyncio`. `semgrep` is invoked once per rule set and the dependency graph is built once and shared across all graph validators.
