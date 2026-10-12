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
Preparation reads source and specifications and can optionally generate OpenAPI
from compiled Spring MVC/Quarkus JAX-RS classes with an isolated SmallRye scanner.
It does not build, start or contact the applications being analyzed. Zero-execution means that static
validation does not run the target application; compilation and static bytecode
analysis are compatible with that approach. Dynamic benchmark execution is used
for research evaluation, with its measurements distinguished from static findings.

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

You need **Python 3.13+**, **[uv](https://github.com/astral-sh/uv)** and **JDK 21+**.
The JDK builds MAZE's Java analyzers, including AutoOAS; it does not build your services.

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
| `--view overview\|detailed\|debug` | Select presentation; default `overview` |
| `--debug` | Alias for `--view debug`; overrides `--view` |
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
| Provider documentation | Supported generated operations missing from declared OpenAPI | Warning only; requires owned generated/declared pairs and supported source evidence; schemas and runtime registration remain unknown |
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

The default **overview** shows the reported outcome, distinct group/finding counts,
specific issue titles and exact disagreements. Compiler-style source frames identify
real file/line coordinates and retained declarations. Supporting services, contracts,
operations, resources and dependency paths appear as compact `extra` entries. Analyzer failures, skipped checks and incomplete coverage
appear separately from application findings. Overview keeps only a short partial-analysis notice; detailed/debug contain coverage explanations, locations and analyzer notes. A clean scan is bounded to analyzed scope.
Groups describe a shared investigation subject, not a proven common root cause.
They are ordered by severity and stable identity; there is no top-N issue limit.

Terminal rendering uses Rich: colored severity, numbered source gutters and
syntax-highlighted declarations. Group IDs and explanatory blocks are omitted. It wraps to narrow terminals and
keeps plain-text output readable. No unavailable source position or suggested-change diff is invented.

**Detailed** output keeps those group relationships and includes every individual
finding, location, rule and evidence, including informational findings.
**Debug** adds original tool messages, check statuses, coverage locations and
extractor capabilities. `--debug` is an alias for debug and takes precedence when
combined with `--view`. Presentation never changes severity or gate decisions.

Findings use canonical `maze:<descriptive-kebab-case-key>` rule IDs and Sonar-style
“X should …” titles, with a specific message, retained source context, and `Help:`
guidance. Analyzer failures appear first; findings sort by severity, then review
priority (contract compatibility, architectural coupling, supporting declarations).
Priority affects presentation only. Check IDs and gate inventories remain stable.

Overview shows every investigation group, but at most three distinct observations,
two representative source frames and six source lines per frame. Omitted evidence
is counted explicitly; `--view detailed` and JSON retain every finding and location.
Similar prose alone never supplies a grouping identity. Structured lists show four
entries by default and all entries in detailed/debug.

Both entrypoints support `--no-color` and `NO_COLOR`. Ordinary Unicode needs no
special font; dumb terminals and incompatible stream encodings use ASCII ornaments.
Saved text is independent of terminal capabilities and contains no ANSI styling.

**Migration:** pillar schema 4 rejects older gate artifacts and legacy finding IDs.
Regenerate reports and update rule-specific benchmark labels; no aliases are supplied.
Prepared artifacts are checked against the updated analyzer fingerprint as usual.

| Previous finding rule ID | Canonical replacement |
| --- | --- |
| `rest.request_compatibility` | `maze:rest-request-compatible` |
| `contract.rest_compatibility` (display fallback) | `maze:rest-route-declared`, `maze:rest-method-declared`, `maze:rest-response-compatible`, or a parameter-specific rule |
| `contract.provider_spec_drift` | `maze:provider-contract-matches-source` |
| `buf.FIELD_*` / `buf.RPC_*` | `maze:buf-<lowercase-kebab-key>` |
| `oasdiff.<key>` | `maze:oasdiff-<key>` |
| Semgrep hardcoded endpoint rules | `maze:endpoints-configurable` |
| `research.microfreshener.wobbly` | `maze:microfreshener-client-resilience` |
| `research.microfreshener.shared_persistency` | `maze:microfreshener-database-owned-by-service` |

The full built-in catalog is in
[`orchestrator/core/rules.py`](orchestrator/core/rules.py).

REST route/method mismatch excerpts use the AST-owned HTTP and path annotation spans,
including multiline annotations, rather than neighboring declarations or unrelated
resilience annotations. Other findings keep their bounded context. Routing excerpts
survive preparation round trips and are rendered from retained evidence; no source
positions are inferred from diagnostic prose. Rerun preparation for older analyzer
fingerprints and run `make setup` after updating the Java helper.



```bash
uv run python main.py --target /path/to/services --all --view overview
uv run python main.py --target /path/to/services --all --view detailed
uv run python main.py --target /path/to/services --all --view debug
```

The pipeline's `run` and `analyze` commands accept the same options. Each pillar
saves the selected view in `report.txt`, plus `detailed.txt`, `debug.txt` and the
full `report.json`. Markdown and CI summaries use native headings/lists with expandable
report context, individual findings and debug evidence. Verified source revision/repository
context supports GitHub links; unknown paths remain readable. The original CLI reports logical checks
only; the pipeline also reports security/energy placeholders explicitly.

See the [reporting inventory and reproducible fixture examples](examples/reporting/README.md)
for every check's grouping boundary. Older/custom findings without structured
presentation evidence remain individual groups; messages are never parsed to
infer service pairs, operations or a common cause. CLI usage errors and pipeline
failures retain the shared diagnostic layout. `NO_COLOR` and `--no-color` remain
supported by the original CLI.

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
Imported logical statuses and counts must agree with their findings and reasons;
success summaries cannot hide errors. These checks do not authenticate reports.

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

Preparation uses **schema 22**; pillar reports use **schema 4**. Older artifacts
are rejected and must be regenerated. A result's `check_id` identifies its validator;
a finding's `rule_id` identifies a specific rule. The
[check inventory](orchestrator/core/checks.py) defines twelve core checks and four
optional supporting checks. Configuration fingerprints detect inconsistencies;
they do not authenticate reports or prove that analysis ran correctly.

Changed-service selection can narrow local findings. Global topology, shared-resource
and contract checks retain repository context. Unresolved destinations or unsupported
source calls trigger conservative service selection.

Preparation now defaults to a directory with `manifest.json` and separate service,
HTTP, topology, contract, protobuf, Maven, Java dependency and scanner modules. `run` writes it under
`prepared/`; `analyze --prepared` accepts that directory. Module checksums and
typed provenance reject damaged or mixed files. An explicit `.json` output still
exports one compatibility file. Pillars also record the complete preparation
fingerprint, including contract selection, so the gate rejects mixed preparations.

Use `--java-dependencies` on `prepare`/`run` to supply an ordered, checksummed
classpath for each service. JavaParser resolves library types and supported Spring
receiver ancestry from those JARs; omitted inputs retain source-only behavior and
applicable uncertainty. See the [dependency input guide](examples/java-dependencies/README.md)
for the manifest, pinned Maven preparation recipe, scope, provenance and relocation.
MAZE does not invoke Maven/Gradle; supplied classpaths do not imply complete resolution.
The native extractor uses stable Java 21 grammar for parsing and source type resolution,
including older Java 17 syntax. Preview features and general pattern-sensitive data flow
are unsupported. Run `make setup` and regenerate prepared analyses after this upgrade.

Use `--generate-openapi` with a source-local generation manifest to generate
Spring MVC/Quarkus JAX-RS provider schemas from SmallRye compiled inputs or
AutoOAS source roots. Declared contracts remain separate;
`--contract-source generated` explicitly prefers generated schemas for existing
REST checks. See the [generation guide and example](examples/openapi/README.md)
for compilation inputs, context paths, coverage limits and format choices.

</details>

## Reusing Code2DFD

`make setup` installs a checksum-pinned [Code2DFD fork](https://github.com/SousaTrashBin/code2DFD/tree/feat/maze-headless-quarkus)
with its own locked Python environment. Enable it during preparation or graph analysis:

```bash
uv run python -m orchestrator.pipeline prepare --target /path/to/services \
  --output /path/to/prepared --code2dfd
uv run python main.py --target /path/to/services --graph --code2dfd
```

The fork runs Code2DFD's extraction and classification on an isolated source snapshot.
It performs no Git checkout, target application execution, endpoint calls or diagram
rendering. Its bounded Quarkus extension recognizes MicroProfile REST-client interfaces
with literal configuration keys/base URIs and explicit default `application.properties`
URL/URI bindings. Dynamic, conflicting, external and profile-dependent destinations
remain unresolved in the default mode; programmatic clients are not covered.

Use `prepare`/`run --deployment-context /path/to/source/maze-deployment.json`
to select reviewed profiles, configuration files, environment values and gateway
routes. Native REST extraction and the fork consume the same source-owned bindings.
Omitted variables stay unknown; explicit null permits placeholder defaults.
External routes keep their topology classification and can explicitly bind a local
OpenAPI document or a selected service's generated/declared contract. Schema-2
contexts support ordered literal gateway prefix rewrites for contract comparisons. Context-sensitive
preparation and pillar reports preserve fingerprints and resolution reasons without
raw environment values. See the [manifest and limitations](examples/deployment/README.md).

Preparation schema 22 stores normalized engine evidence in `architecture.json`, with
the engine revision, source identity, service ownership, relationship kinds and source
locations. Only source-owned HTTP flows with known Java locations enter the call graph;
deployment, broker and database relationships remain separate. Legacy traces with
uncertain line numbering retain unknown positions. Configuration values and credentials
are omitted from imported architecture evidence. Later pillar jobs reuse the saved
facts. Regenerate older prepared artifacts after updating MAZE.

Code2DFD enrichment retains explicit heuristic coverage and does not implement the
security or energy pillars. Its upstream authors and Apache-2.0 license remain credited
in the fork.

Application-call imports require a matching MAZE HTTP declaration or call at the
same owned source location and with the same resolved destination. Unsupported or
disagreeing relationships remain research evidence with coverage diagnostics.
Client annotations must resolve to the supported Spring/MicroProfile qualified
types; a lookalike annotation does not establish a client. This bounded import
policy favors trustworthy corroboration over additional heuristic edges.

## Reusing AutoOAS

`make setup` installs a checksum-pinned [AutoOAS fork](https://github.com/SousaTrashBin/AutoOAS/tree/2c881a508037779d3e1f420662e89d9491a64637)
and compiles only that analyzer with its isolated, checksum-locked dependencies.
Select `"generator": "autooas"` for a service in the existing `--generate-openapi`
manifest, with explicit source roots, framework, profile and deployment context.
See the [source generation example](examples/openapi/maze-autooas.json) and
[generation guide](examples/openapi/README.md).

The source-only entry point reuses AutoOAS's Spoon parser, endpoint/response analysis
and DTO schema transformers on an isolated source snapshot. It does not invoke
target Maven/Gradle scripts, compile/load target classes, start services or call
endpoints. Quarkus uses Jakarta JAX-RS, with bounded `Uni<T>` and typed
`RestResponse<T>` body extraction, simple class profile selection and MicroProfile
REST-client exclusion. Application paths are retained and joined to the explicit
deployment prefix. Unsupported profile/property conditions fail rather than
produce a claimed complete schema.

Preparation schema 22 retains the selected generator, revision, profile, source fingerprints
and explicit coverage in generated contract evidence. Later jobs reuse the saved
schemas, while declared contracts remain separate. Source dependency types, custom
serializers, streaming shapes and complete response behavior remain unknown.
Provider/spec drift checks supported positive operation inventories; schema/serialization drift and security/energy pillars remain unimplemented.
The fork preserves the upstream Apache-2.0 license and academic attribution.

The consumer checker now projects qualified Jackson names/ignore/access annotations
on public fields and record components in opposite request/response directions.
Recognized Spring/Quarkus dependencies select the bounded default Jackson model;
custom mapper/provider source, competing serializers, dependency profiles/exclusions
and serializer configuration retain explicit gaps. Saved selections are rechecked
against owned source evidence. Nested concrete DTOs and arrays/List/Set retain full
wire paths; recursive, composed and unresolved branches remain partial coverage.
Presence/nullability/coercion and runtime converter selection are not guaranteed.

The pinned AutoOAS revision `2c881a508037779d3e1f420662e89d9491a64637` preserves
Jackson read/write access flags, honors `JsonIgnore(false)` and extracts record
components without synthetic properties. `make setup` installs this published
revision and verifies its archive checksum. Provider/schema drift and runtime
behavior remain outside these repairs.

## Piloting microFreshener

`make setup` installs the checksum-pinned [microFreshener-core fork](https://github.com/SousaTrashBin/microFreshener-core/tree/feat/maze-headless-evidence)
in an isolated Python environment. Its headless entry point reuses the upstream
model, JSON importer and selected smell engine. Spring and Quarkus use MAZE's
shared database and direct-client resilience facts; no framework parser is duplicated in the fork.

```bash
uv run python -m orchestrator.pipeline prepare \
  --target /path/to/services --output /tmp/maze-prepared
uv run python -m orchestrator.pipeline pilot-microfreshener \
  --target /path/to/services --prepared /tmp/maze-prepared \
  --output /tmp/maze-microfreshener-pilot
```

The pilot defaults to **shared persistence** and **wobbly interactions**. Repeat
`--detector shared-persistency` / `--detector wobbly` to select either or both.
Only shared persistence has a native comparator, using the same extracted facts.
Seven other catalog entries have explicit skip reasons. Upstream refactoring
suggestions are retained as design options and are never applied.

Wobbly evidence is per direct Spring Feign or Quarkus annotated REST-client method,
with stable source identities, nullable timeout/circuit-breaker states and
sanitized provenance. The initial versioned models cover declared Quarkus 3.32.2
REST-client/fault-tolerance dependencies and OpenFeign 4.3.0 / Feign 13.6.
A source-local `--deployment-context` on preparation selects profiles and relevant
environment inputs. Explicit null means a variable is absent; omitted overrides
remain unknown. Missing annotations do not establish absence. Unsupported versions,
custom components, inherited clients and uncertain configuration produce coverage
gaps. Connect/retry/fallback/health-check settings alone do not prove response wait
protection. See the [labeled examples](tests/fixtures/labeled/resilience/README.md)
for reviewed manifests and both protected and unprotected variants.

A WARNING requires both protections to be established absent in this bounded
client model. It does not prove invocation, failure propagation or the absence of
caller-side guards. External/unresolved destinations are outside the internal rule.
No target services or endpoints are executed.

Use a new output directory. Schema-2 `microfreshener.json`, `report.txt` and
`summary.md` record source/preparation/context/engine identities, operation evidence,
detector-specific coverage and analysis time. Preparation schema 22 stores these
facts in `http.json`; regenerate older preparations. These experimental artifacts
remain separate from logical checks and CI gate evidence. Exit 0 means completed
selected analysis without a shared-persistence comparison disagreement; warnings
and partial coverage remain visible. Failure or disagreement returns 1. Wobbly has
no native comparator. Agreement on shared inputs does not establish accuracy.

Literal database references do not establish active deployment profiles or runtime
connections. With a deployment context, SQLite mappings outside selected inputs
are excluded, so Helm does not inherit Compose mounts. The fork's focused detector,
importer and model tests pass; its full historical suite retains reproduced upstream
team-analysis failures and missing optional Kubernetes-refiner dependencies.
Security and energy remain unimplemented.

## Scope and limitations

MAZE uses static source evidence, existing contracts and optional annotation-derived
provider schemas. In particular:

- REST payload checks support scalar, flat and bounded nested public-field/record DTO
  shapes, arrays and resolved List/Set elements under a selected default Jackson model.
  Beans/inheritance, maps/wildcards, arbitrary generic DTOs, custom serialization, runtime values and ambiguous media
  selection can remain unchecked.
- Graph paths represent possible dependencies. They do not prove request-level chains,
  deadlocks, call frequency or energy consumption. Cycles use strongly connected
  components and representative witnesses; path exploration has a work budget.
- Dynamic URLs, deployment aliases, profiles, reflection and unresolved inheritance
  limit source resolution. The Java extractor statically inspects explicitly selected
  per-service dependency JARs; missing ancestors remain unknown.
  The optional provider generator indexes selected compiled classes/JARs without
  loading target classes. Source/bytecode correspondence and runtime registration
  remain explicit limits; independent provider/spec agreement is still pending.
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

Compare the research integrations on twelve labeled Spring/Quarkus cases:

```bash
uv run python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/integrations/manifest.json \
  --compare-integrations --output /tmp/maze-integration-comparison.json
```

This runs native, Code2DFD, AutoOAS and combined preparation with shared deployment
inputs. It retains prepared bundles beside a new output path and measures each
case's labeled detector, coverage and preparation time. Finding mismatches or
engine failures return a nonzero exit status. Partial coverage remains explicit
and suppresses aggregate precision/recall. These controlled source fragments do
not establish runtime correctness or general accuracy; see the
[corpus notes](tests/fixtures/labeled/integrations/README.md).

</details>


Topology recovery evaluation can select native and Code2DFD without generating
provider contracts:

```sh
uv run python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/topology/manifest.json \
  --compare-integrations --variant native --variant code2dfd \
  --output /tmp/maze-topology-comparison.json
```

`--variant` is repeatable and requires `--compare-integrations`. Without it, the
existing four variants run and AutoOAS generation manifests are required. Evaluation
manifest schema 4 adds owned dependency/unresolved-location labels; schemas 1–3
remain supported. Comparison reports use schema 4 and retain unique edges, every
source evidence location, external/unknown classification, supplied-binding
attribution and cycle witnesses. Missing recoveries remain visible; engine failures
are incomplete cases rather than misses. Supplied Code2DFD destination bindings
are corroboration, not independently recovered destinations. These static
source-fragment cases do not establish executed calls or representative accuracy.
The normal CI gate and preparation schema remain unchanged.

Schema-4 topology labels require comparison mode. Select `--variant native`
for a native-only run; the older single-detector path rejects topology labels
rather than ignoring them.
