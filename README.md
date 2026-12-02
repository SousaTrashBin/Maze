<p align="center"><img src="assets/maze-banner.svg" alt="MAZE: Microservices Analysis with Zero Execution" width="860"></p>

<p align="center">
  <a href="https://github.com/SousaTrashBin/Maze/actions/workflows/ci.yml"><img src="https://github.com/SousaTrashBin/Maze/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.13%2B-3776ab" alt="Python 3.13+">
  <img src="https://img.shields.io/badge/targets-Spring%20Boot%20%7C%20Quarkus-6db33f" alt="Spring Boot and Quarkus">
  <img src="https://img.shields.io/badge/GitHub%20Action-available-2088ff" alt="GitHub Action">
</p>

<p align="center"><b>Catch cross-service breakage in microservice pull requests, without building or running anything.</b></p>

MAZE reads an application's source code, configuration, deployment files and API contracts,
builds one model of how the services talk to each other, and checks that model in CI. It finds
the problems that per-service linters miss: a client calling a route its provider no longer
declares, a breaking contract change, a dependency cycle, two services sharing a database.

- **Zero execution.** MAZE never builds, generates code for, starts or calls the target
  application. It only needs a checkout.
- **Cross-service by design.** Every check runs on one application model, so findings name both
  sides: the consumer, the provider and the evidence that links them.
- **Honest coverage.** Unsupported code, ambiguous ownership and skipped checks are reported as
  coverage gaps. An incomplete scan never passes as a clean one.
- **One CI decision.** Findings, coverage and the pass/block decision are kept separate in a
  single JSON report, with terminal and Markdown views for people.

## Quick start

Requirements: Python 3.13+, [uv](https://docs.astral.sh/uv/) and JDK 21+.

```bash
git clone https://github.com/SousaTrashBin/Maze.git && cd Maze
make setup     # Python dependencies and checksum-pinned analyzers
uv run --locked --no-sync python -m orchestrator.pipeline run --target /path/to/application
```

Example on a two-service fixture where the consumer calls a route the producer does not declare
(abridged):

```text
MAZE · rest-broken ──────────────────────────────────────────────
Run         Completed
Coverage    Partial
Gate        Blocked
  Logical errors block CI.
Findings    4 issue groups · 4 findings (1 error, 3 warnings, 0 informational)

G001 ERROR: Possible HTTP route mismatch · 1 finding
  producer does not declare REST path /missing.
  Source: consumer/Client.java:1
  Consumer: consumer
  Producer: producer
  Request: GET /missing
  Producer contracts: producer/openapi.json
  Review: Check the call path and producer contract, including gateway rewrites and API versions.
  Rule: maze:rest-route-declared
```

The exit code is non-zero when the gate blocks or the analysis is incomplete.

## Use in GitHub Actions

```yaml
jobs:
  maze:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - uses: SousaTrashBin/Maze@<commit-sha>
        with:
          target: .
```

The action installs pinned analyzers, runs the same command and uploads the reports as an
artifact, also when analysis fails. To check a pull request against its base, check the base out
next to it and pass `baseline-path`. See [GitHub Action](examples/reporting/github-action.md)
for every input and output.

## What it checks

All 33 checks run on every scan. **Core** checks can block a change; **supporting** checks are
review warnings and never block on their own.

| Area | Core checks | Supporting checks |
| --- | --- | --- |
| Contracts | REST compatibility, OpenAPI diff against a baseline, gRPC compatibility, provider spec drift, API versioning | OpenAPI tooling, protobuf declarations, JSON validation, controller layering |
| Communication graph | Cyclic dependencies, message chains, hub-like services, chatty calls | ESB usage |
| Infrastructure | Hard-coded endpoints, shared persistence, shared libraries, client resilience | CI, gateway, health and observability declarations; service size; too many standards; wrong cuts; service intimacy; manual configuration; multiple instances per host; no health check; local logging; insufficient monitoring; timeouts; microservice greedy |
| Energy (report-only) | — | Per-request work deltas against `--baseline`: requests, data accesses and statements per service for each entry endpoint, with optional calibrated CPU and energy estimates |

Together they cover the smell catalogs of [MSANose](https://doi.org/10.3390/app10217800) and
[MARS](https://doi.org/10.1016/j.jss.2023.111755). Some are approximations: health, logging,
monitoring and circuit-breaker presence are read from declared dependencies and deployment
files, and service size uses MAZE's own measurement. Every finding shows the thresholds it used. Findings are bounded static
observations, not proof of runtime behavior.

**Inputs MAZE understands:** Java (Spring Boot, Quarkus) and Python HTTP clients; OpenAPI 3 and
protobuf contracts; Spring and Quarkus configuration; Docker Compose, Dockerfiles, Kubernetes
manifests and Nginx; Kafka messaging; Maven builds (Gradle projects are recognized as
services). Swagger 2 documents
and other unsupported inputs are reported as coverage gaps.

## How it works

```mermaid
flowchart LR
    A[Checkout] --> B[Capture inputs once]
    B --> C[Extract facts<br/>Semgrep · JavaParser<br/>Code2DFD · AutoOAS]
    C --> D[Application model]
    D --> E[Logical checks]
    D --> H[Energy work deltas]
    D -. planned .-> F[Security]
    E --> G[Decision + reports]
    H --> G
```

MAZE captures and fingerprints the inputs once, so every analyzer sees the same bytes. The
extractors feed one application model, and oasdiff and Buf compare captured contracts with a
baseline. The energy pillar compares, per entry endpoint, how many requests, data accesses and
statements each service runs for one request in the baseline and the candidate, and warns when
work rises. Pass a benchmark calibration profile to estimate relative CPU change for the recorded
traffic mix. Profiles fitted with metered energy can also estimate relative energy change.
The energy check is advisory and stays incomplete when the baseline or call coverage is missing.
The security pillar reports `NOT_IMPLEMENTED` with null metrics.

## Options

| Option | Default | Effect |
| --- | --- | --- |
| `--target PATH` | required | Application checkout to analyze |
| `--baseline PATH` | none | Existing baseline checkout for evolution checks |
| `--energy-calibration PATH` | none | Benchmark calibration profile for relative impact estimates |
| `--deployment-context PATH` | auto | Select one deployment context when several exist |
| `--output PATH` | temporary folder | Fresh report folder outside both checkouts |
| `--view` | `overview` | `overview`, `detailed` or `debug` |
| `--policy-mode` | `enforce` | `report` publishes the decision without failing on findings |
| `--require-complete-coverage` | off | Also block on coverage gaps and skipped checks |
| `--chain-length N`, `--hub-degree N` | 4, 5 | Graph thresholds |

Each run writes `report.json` (complete results, coverage, pillars and decision), `report.txt`
and `summary.md`. See [Reports](examples/reporting/README.md).

## Documentation

| Topic | Where |
| --- | --- |
| Reports, views and the CI decision | [examples/reporting](examples/reporting/README.md) |
| Analyzers, supporting checks and labelled evaluation | [examples/integrations](examples/integrations/README.md) |
| Deployment contexts | [examples/deployment](examples/deployment/README.md) |
| OpenAPI evidence | [examples/openapi](examples/openapi/README.md) |
| Performance and timing | [examples/development/performance.md](examples/development/performance.md) |
| Architecture and contributing | [examples/development](examples/development/README.md) |

The [maze-benchmark](https://github.com/SousaTrashBin/maze-benchmark) repository holds the
24-project evaluation corpus, the comparison with MSANose and MARS, and the energy test pipeline.

## Development

```bash
make setup
make check     # Ruff, mypy, unit, integration (real analyzers), E2E and actionlint
```

actionlint is installed separately (`brew install actionlint` on macOS).

## License

MIT. See [LICENSE](LICENSE).
