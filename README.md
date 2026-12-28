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

- **Zero execution.** A MAZE scan never builds, generates code for, starts or calls the target
  application. It only needs a checkout.
- **Cross-service by design.** Every check runs on one application model, so findings name both
  sides: the consumer, the provider and the evidence that links them.
- **Honest coverage.** Unsupported code, ambiguous ownership and skipped checks are reported as
  coverage gaps. An incomplete scan never passes as a clean one.
- **One CI decision.** Findings, coverage and the pass/block decision are kept separate in a
  single JSON report, with terminal and Markdown views for people.

## Quick start

Requirements: Python 3.13+, [uv](https://docs.astral.sh/uv/) and JDK 21+.
The standard setup supports macOS on Apple Silicon and Linux on arm64 or x86_64.

```bash
git clone https://github.com/SousaTrashBin/Maze.git && cd Maze
make setup     # Python dependencies and checksum-pinned analyzers
uv run --locked --no-sync python -m orchestrator.pipeline run --target tests/fixtures/labeled/rest-broken
```

This included example has two services. The consumer calls a route the producer does not declare,
so MAZE blocks it (abridged):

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

The exit code is non-zero when the gate blocks or the analysis is incomplete. To analyze your own
application, change `--target`. See [Options](guides/options.md).

## Use in GitHub Actions

Add this file to your project as `.github/workflows/maze.yml`:

```yaml
name: MAZE
on: pull_request
permissions:
  contents: read
jobs:
  maze:
    uses: SousaTrashBin/Maze/.github/workflows/check.yml@main
```

MAZE compares each pull request with its base branch and uploads a report. It does not fail the
pull request because of findings. Incomplete analysis still fails.

To block on logical errors, add:

```yaml
    with:
      policy-mode: enforce
```

There is no release yet, so `@main` uses the newest MAZE. Use a full commit SHA instead to keep one
version. For your own jobs and every option, see [GitHub Action](guides/github-action.md).

## What it checks

MAZE runs 33 logical checks. REST compatibility, OpenAPI diff, and gRPC compatibility can
produce errors that block a change. The other core checks and the supporting checks report
review warnings.

| Area | Core checks | Supporting checks |
| --- | --- | --- |
| Contracts | REST compatibility, OpenAPI diff against a baseline, gRPC compatibility, provider spec drift, API versioning | OpenAPI tooling, protobuf declarations, JSON validation, controller layering |
| Communication graph | Cyclic dependencies, message chains, hub-like services, chatty calls | ESB usage |
| Infrastructure | Hard-coded endpoints, shared persistence, shared libraries, client resilience | CI, gateway, health and observability declarations; service size; too many standards; wrong cuts; service intimacy; manual configuration; multiple instances per host; no health check; local logging; insufficient monitoring; timeouts; microservice greedy |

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
    E --> G[Decision + reports]
    D -.-> H[Energy estimate<br/>planned]
    P[Method costs<br/>measured once per release] -.-> H
    H -.-> G
```

MAZE captures and fingerprints the inputs once, so every analyzer sees the same bytes. The
extractors feed one application model, and oasdiff and Buf compare captured contracts with a
baseline. The dashed [energy estimate](#energy-planned) is planned. The security pillar reports
`NOT_IMPLEMENTED` with null metrics.

Each run writes `report.json` (complete results, coverage, pillars and decision), `report.txt`
and `summary.md`. See [Reports](guides/reports.md).

## Energy (planned)

This part is not implemented yet. MAZE will estimate how a change affects the energy and resources
each endpoint uses. Costs are measured once per release, outside CI. In CI, each change is
estimated from source, without running the application.

1. **Workload.** The application's own end-to-end or performance tests are used. If it has none,
   LLM agents write a load test from the API contracts, the documentation and the application
   model. A person reviews it, and later runs repeat it without the agents.
2. **Cost per method.** The application runs under this workload with a profiler on every service.
   The profile stores how much CPU time, memory, network and disk one call of each method uses.
   Readings from RAPL, the processor's energy counter, convert CPU time into joules. Network
   traffic is converted with an assumed factor, and memory and disk stay in bytes.
3. **Estimate.** For each endpoint, MAZE counts how often a request calls each method in the old
   and in the new source, and multiplies the difference by the stored costs. A changed method
   starts from its old cost, adjusted for the database queries, remote calls and messages added or
   removed. New local computation, such as a sort, is left out. The report shows the expected
   change, the methods behind it and the coverage gaps. The estimate never blocks a change.

The energy result in current reports comes from an earlier experiment. It counts the service
calls, data accesses and statements behind each request and compares them with `--baseline`. See
[Reports](guides/reports.md#energy-and-security).

## Documentation

| Topic | Where |
| --- | --- |
| Command options | [guides/options.md](guides/options.md) |
| GitHub Action | [guides/github-action.md](guides/github-action.md) |
| Reports, views and the CI decision | [guides/reports.md](guides/reports.md) |
| Analyzers, checks and labeled evaluation | [guides/analyzers.md](guides/analyzers.md) |
| Earlier energy experiment | [guides/calibration.md](guides/calibration.md), [energy-test](energy-test/README.md) |
| Deployment contexts | [guides/deployment.md](guides/deployment.md) |
| Performance and caches | [guides/performance.md](guides/performance.md) |
| Architecture | [guides/development.md](guides/development.md) |
| Contributing and security | [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) |

## Development

```bash
make setup
make check     # Ruff, mypy, unit, integration (real analyzers), E2E and actionlint
```

actionlint is installed separately (`brew install actionlint` on macOS).

## License

MIT. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for third-party code.
To cite MAZE, use [CITATION.cff](CITATION.cff).
