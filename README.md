<p align="center">
  <img src="assets/maze-banner.svg" alt="MAZE — Microservices Analysis with Zero Execution" width="960">
</p>

<p align="center">
  <img src="assets/maze-badges.svg" alt="Python 3.13+, Java source adapters, research prototype" width="548">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-maze-checks">Capabilities</a> ·
  <a href="#reports-and-ci-decisions">Reports</a> ·
  <a href="#scope-and-limitations">Limitations</a> ·
  <a href="#development">Development</a>
</p>

**Find cross-service contract problems and microservice smells before running your applications.**

MAZE reads source code, configuration and existing API specifications to identify
contract mismatches, dependency cycles and coupling risks. It produces findings and
coverage limits that developers can review locally or use in a CI/CD gate.
It does not build, start or contact the applications being analyzed.

The current source adapters focus on **Java microservices using Spring Boot or
Quarkus with Maven**. Logical validation is implemented within explicit bounds;
energy estimation and security analysis remain planned research modules.

## Why MAZE?

A change in one service can affect its consumers. A removed endpoint, an incompatible
payload or a new dependency can be difficult to assess from that service alone.
MAZE brings contracts and repository-wide dependencies into the same static analysis
so developers can review those changes before deployment.

MAZE is a research prototype developed at **LASIGE, Universidade de Lisboa**, for
*Zero-Execution Logical Validation and Energy Estimation of Microservices using CI/CD*.
The broader research investigates static logical validation, energy estimation and
security feedback. Today's implementation addresses microservice smells and
cross-service contract compatibility; it does not provide energy or security scores.

## Quick start

You need **Python 3.13+**, **[uv](https://github.com/astral-sh/uv)** and **JDK 17+**.
The JDK is used for MAZE's own JavaParser helper, not to build your services.

From the root of a checkout of this repository:

```bash
make setup

uv run python main.py --target /path/to/services --all
```

Setup installs locked Python dependencies and checksum-pinned analyzer tools.
Re-run it after dependency or Java helper changes.
Supply existing OpenAPI specifications when checking REST contracts.

Compare against a baseline, or inspect coverage details:

```bash
uv run python main.py --target /path/to/services --all --baseline /path/to/baseline
uv run python main.py --target /path/to/services --all --debug
```

<details>
<summary>CLI options</summary>

| Option | Purpose |
| --- | --- |
| `--target`, `-t` | Root of the repository to analyze; required |
| `--all`, `-a` | Run all core logical groups |
| `--infra`, `--contract`, `--graph` | Select one or more groups instead |
| `--baseline`, `-b` | Directory containing baseline contracts |
| `--include-supporting-checks` | Add local declaration and tooling checks |
| `--chain-length` | Suspicious dependency path length in services; default `4` |
| `--hub-degree` | Suspicious incoming/outgoing degree; default `5` |
| `--debug` | Show coverage, informational findings and all check statuses |
| `--no-color` | Disable terminal colors; `NO_COLOR` is also respected |

Select `--all` or at least one group. Run `uv run python main.py --help` for usage.
Complete-coverage policy is configured on the staged pipeline's `gate` command,
not this CLI.

</details>

## What MAZE checks

Core logical checks run with `--all`. Findings describe what the available static
evidence establishes, rather than claiming that a runtime failure occurred.

| Area | Checks | Main boundary |
| --- | --- | --- |
| REST contracts | Consumer routes, HTTP methods, required queries and bounded request/response shapes | Existing producer OpenAPI contracts and supported client patterns |
| Contract evolution | OpenAPI and gRPC compatibility against baseline contracts | Baseline required; unresolved schemas retain coverage gaps |
| gRPC schemas | Replicated RPC methods, payloads and streaming modes | Client/server source roles are not inferred |
| Service topology | Cycles, long dependency paths, hubs and loop HTTP call candidates | Possible dependencies, not observed request chains |
| Shared resources | Shared database identities and repository-local Maven libraries | Dynamic configuration and external dependency resolution remain limited |
| Endpoint declarations | API version routing and hardcoded endpoint candidates | Recognized declarations and configuration patterns |

`--include-supporting-checks` adds OpenAPI tooling declarations, protobuf declaration
hygiene, JSON body validation annotations and controller layering candidates.
These checks provide supporting evidence about local declarations.

<details>
<summary>Supported calls, messaging and service identity</summary>

HTTP extraction supports bounded Spring `RestTemplate`, Feign and Quarkus
`@RegisterRestClient` operations. Literal `WebClient` URLs contribute topology
facts; that does not imply full WebClient contract validation. JavaParser supplies
HTTP call arguments, receiver provenance and annotated client declarations.
Known non-HTTP helpers are excluded; unresolved receivers retain uncertainty.

Spring Kafka and Quarkus reactive messaging can contribute possible dependencies
when explicit broker/topic configuration matches. Custom factories, other messaging
systems and unresolved peers retain gaps. Delivery behavior, consumer-group routing
and messaging payload compatibility are not inferred.

Use the same logical service name across folders, application configuration,
Compose aliases and client destinations. Lowercase names with hyphens are recommended;
`payment_service`, `PaymentService` and `payment-service` share a lookup key.
Original identities remain in reports. Colliding aliases remain ambiguous, and
external peers are excluded from local service resolution.

Contract ownership keys in `maze-contracts.json` use exact discovered service IDs.
Classes, variables, routes, query parameters and Kafka topics keep their own naming
rules; their names alone do not establish which service a call contacts.

</details>

## Reports and CI decisions

Illustrative terminal output:

```text
MAZE analysis

REST consumer compatibility

error: payments does not declare REST path /removed.
  --> orders/src/main/java/PaymentsClient.java:18
   = rule: contract.rest_compatibility
   = consumer: orders
   = producer: payments
   = request: GET /removed

Analysis failed · 1 error · 0 warnings
```

Findings lead with `error: message` or `warning: message`, followed by the location,
captured context and labeled details. Rule IDs appear on a separate `= rule:` line.
CLI usage errors and pipeline failures use the same diagnostic layout.
Normal output shows errors, warnings and scan failures. `--debug` adds coverage,
check statuses, informational findings and original tool messages. Saved text reports
use the same layout; JSON retains full evidence and Markdown summarizes findings.

| Result | Meaning | Default decision |
| --- | --- | --- |
| Error | A supported contract check establishes incompatibility under its policy | Fails |
| Warning | A structural smell, declaration risk or gRPC replica difference needs review | Does not fail on its own |
| Incomplete analysis | A scanner failed or an input could not be processed | Fails |
| Coverage gap or explicit skip | Part of the intended analysis remains unchecked | Recorded; strict coverage policy rejects it |

A passing scan means the selected checks found no blocking issues within their
coverage. It does not prove complete correctness, security or energy efficiency.

### Staged CI pipeline

The pipeline separates **preparation**, **analysis** and **policy**, allowing jobs to
reuse extraction facts and keep repository-wide context.

```mermaid
flowchart LR
    A[Source, configuration and contracts] --> B[Shared preparation]
    B --> C[Logical validation]
    C --> D[Findings and coverage]
    D --> E[CI policy decision]
```

Run the stages together and save reports outside the analyzed source tree:

```bash
uv run python -m orchestrator.pipeline run \
  --target /path/to/services --output /path/to/maze-reports
```

Security and energy reports currently use `NOT_IMPLEMENTED` with null metrics.
The default gate requires logical validation; those placeholders do not represent
successful security or energy analysis.

<details>
<summary>Separate jobs, strict coverage and artifact migration</summary>

The pipeline exposes `prepare`, `analyze`, `gate` and `run` subcommands.
Use `--help` on each stage for its required inputs.
The gate checks expected revisions, fingerprints, check inventory and recorded
analysis settings, including scope, chain length and hub degree.
Missing, duplicate, incomplete or inconsistent reports block acceptance.

For separate jobs, use the same analysis settings when evaluating their reports:

```bash
uv run python -m orchestrator.pipeline gate \
  --input /path/to/maze-reports --output /path/to/maze-decision \
  --expected expected.json --chain-length 6 --hub-degree 8 \
  --require-complete-coverage
```

Here `expected.json` maps sample names to expected source revisions. The example
expects core checks with thresholds `6` and `8`; analyze with those same thresholds.
Add `--include-supporting-checks` to both stages when using the extended scope.
`run` uses its analysis settings as the intended gate configuration automatically.

Preparation uses **schema 13**; pillar reports use **schema 3**. Older artifacts
are rejected and must be regenerated. A result's `check_id` identifies its validator;
a finding's `rule_id` identifies a specific rule. The
[check inventory](orchestrator/core/checks.py) defines eleven core checks and four
optional supporting checks. Configuration fingerprints detect inconsistencies;
they do not authenticate reports or prove that analysis ran correctly.

Changed-service selection can narrow local findings. Global topology, shared-resource
and contract checks retain repository context. Unresolved destinations or unsupported
source calls trigger conservative service selection.

</details>

Use `prepare`/`run --java-dependencies` to select checksummed, per-service dependency JARs for static Java type resolution. MAZE does not invoke Maven/Gradle or load target classes. See the [dependency input guide](examples/java-dependencies/README.md) for provenance and coverage limits.

Preparation defaults to a directory containing `manifest.json` and checksummed fact modules. `analyze --prepared` accepts that directory; an explicit `.json` output retains single-file export. Regenerate older preparations after updating MAZE.

The decision gate verifies imported finding counts and statuses against their evidence and rejects mixed preparation fingerprints. These checks establish consistency, not artifact authenticity.

Use `--generate-openapi` to generate Spring MVC/Quarkus JAX-RS schemas from explicit compiled inputs with SmallRye; `--contract-source generated` selects them for existing checks. Declared schemas remain separate. See the [generation guide](examples/openapi/README.md). Target applications are not built or executed.

## Scope and limitations

MAZE uses static source evidence and existing contracts. In particular:

- REST payload checks support scalar and flat DTO shapes within documented bounds.
  Nested/generic payloads, custom serialization, runtime values and ambiguous media
  selection can remain unchecked.
- Graph paths represent possible dependencies. They do not prove request-level chains,
  deadlocks, call frequency or energy consumption. Cycles use strongly connected
  components and representative witnesses; path exploration has a work budget.
- Dynamic URLs, deployment aliases, profiles, reflection and unresolved inheritance
  limit source resolution. The Java extractor does not load application dependency jars.
- Maven analysis handles repository-local parents and properties. External parents,
  BOMs, profiles and transitive dependencies are not fully resolved; Maven modules
  are not guaranteed to map one-to-one to deployed services.
- Python and other non-Java source adapters remain unimplemented. Detected unsupported
  source retains coverage gaps, including JavaScript/TypeScript module extensions.
  The source inventory cannot guarantee recognition of every custom construct.

**Energy estimation and security analysis remain research work.** Energy models need
calibration and uncertainty bounds; security targets, rules and thresholds still need
to be defined. Neither topology warnings nor code complexity are energy measurements.

## Development

```bash
make setup
make check
```

`make check` runs Ruff, formatting, mypy, unit/integration/E2E tests and actionlint.
Install actionlint separately; on macOS, use `brew install actionlint`.
Analyzer tests use isolated fixtures and real scanner tools without building or
executing the fixture microservices.

For focused checks, use `make lint`, `make typecheck`, `make unit`,
`make integration` or `make e2e`.

<details>
<summary>Code structure and evaluation</summary>

| Directory | Responsibility |
| --- | --- |
| `orchestrator/core` | Typed facts/results, scanner adapters, service discovery and invocation-scoped caches |
| `orchestrator/logical_analysis` | Contract, topology and infrastructure validators |
| `orchestrator/pipeline` | Portable preparation, pillar reports, serialization and gate policy |
| `orchestrator/cli` | CLI options, validator selection and terminal reporting |
| `orchestrator/evaluation` | Labeled evaluation and separate runtime evidence workflows |
| `tests` | Unit, real-scanner integration and CLI regression tests |

Validators return immutable `ValidationResult` objects. Shared runner failures become
incomplete results; cancellation propagates. Use `to_dict()` at serialization
boundaries. Standalone graph-validator calls rebuild facts; explicit extraction
scopes share them within an invocation.

Run the eighteen labeled cross-service source-fragment cases:

```bash
uv run python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-evaluation.json
```


</details>
