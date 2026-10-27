<p align="center">
  <img src="assets/maze-banner.svg" alt="MAZE — Microservices Analysis with Zero Execution" width="960">
</p>

**Find cross-service contract problems and microservice smells before running your applications.**

MAZE reads source, configuration and API specifications, then reports findings and
coverage limits for local review or CI decisions. Its source adapters support bounded
**Java Spring Boot and Quarkus microservices with Maven**. It is a research prototype
at LASIGE, Universidade de Lisboa.

Static analysis does not run target applications or contact their endpoints.
Compilation and static bytecode inspection are compatible with zero-execution;
MAZE can inspect supplied compiled inputs but does not build targets itself.
Dynamic benchmark measurements belong to separate research evaluation.
**Security and energy analyzers are not implemented.**

## Quick start

Install **Python 3.13+**, **[uv](https://github.com/astral-sh/uv)** and **JDK 21+**.
From this repository's root:

```bash
make setup
uv run --locked --no-sync python main.py --target /path/to/services --all
```

Setup installs locked dependencies and checksum-pinned analyzers, and builds MAZE's
Java helpers. Repeat it after dependency or helper changes. Supply existing producer
OpenAPI contracts for REST compatibility checks.

Useful options:

| Option | Purpose |
| --- | --- |
| `--all` | Run the 12 core logical checks |
| `--infra`, `--contract`, `--graph` | Select logical groups |
| `--baseline PATH` | Compare existing baseline contracts |
| `--extraction-mode research\|native` | Research engines by default; native mode for comparisons |
| `--deployment-context PATH`, `--generate-openapi PATH` | Select reviewed provider/deployment inputs |
| `--baseline-generate-openapi PATH` (staged CLI) | Generate old contracts from a separate baseline-local manifest |
| `--contract-source auto\|declared\|generated` | AutoOAS provider contracts preferred by default |
| `--include-supporting-checks` | Add four declaration/tooling checks |
| `--view overview\|detailed\|debug` | Choose report detail; overview is the default |
| `--chain-length N`, `--hub-degree N` | Set graph thresholds; defaults are 4 and 5 |
| `--no-color` | Disable colors; `NO_COLOR` is also respected |

Select `--all` or at least one group. Each command's `--help` lists its options.

Research mode uses Code2DFD for topology and AutoOAS for supported provider
operations and schemas. AutoOAS requires an explicit generation manifest or a
reviewed deployment selection with owned Java sources and a resolvable prefix.
Missing selections retain available documentation findings with incomplete
coverage. Declared contracts remain separate for drift and baseline comparison.
Native consumer types, serializer direction, routing/response witnesses and loop
locations remain complementary facts. `--code2dfd` is a compatibility alias and
conflicts with native mode; infrastructure-only CLI selection does not acquire
provider or architecture engines.

## What MAZE checks

| Area | Implemented checks | Main boundary |
| --- | --- | --- |
| REST | Consumer routes, methods, required parameters and directional request/response shapes | Supported client patterns and owned OpenAPI; bounded Jackson/nested object/collection evidence |
| Provider documentation | Method-specific generated operations missing from declared OpenAPI; qualified scalar 200 JSON drift | Supported source-owned declarations; no full schema or runtime agreement |
| Evolution | OpenAPI baseline changes, RPC-method availability and Buf WIRE_JSON replica/baseline payload compatibility | Existing contracts; gRPC source client/server roles and actual use remain unknown |
| Topology | Cycles, long paths, hubs and HTTP calls inside loops | Possible dependencies; no measured traffic, request chains or energy |
| Coupling | Shared database/library references and hardcoded endpoints | Static identities and declarations; deployment/dependency uncertainty stays explicit |
| Supporting checks | OpenAPI tooling, protobuf declarations, JSON validation annotations and controller layering | Optional local hygiene; no proof of cross-service failure |

Owned JSX/TSX sources are reported as unsupported, including in mixed Java repositories;
they retain coverage gaps through portable preparation and strict policy.
With an explicit deployment context, network database sharing uses selected profile
and environment settings; inactive defaults and unresolved values cannot establish sharing.

Service ownership, ambiguous aliases, dynamic configuration and unsupported sources
retain coverage gaps. Selected Jackson beans/records support directional aliases,
NON_NULL omission, null-rejecting setters and required record input properties.
Possible policy disagreements are warnings; actual values, coercion and arbitrary
serializer behavior remain unknown. A clean result applies only
to the analyzed scope.

OpenAPI evolution findings include conservative source-operation consumer context
where method, owned route and selected server prefix uniquely match. Declarations
and call sites are labeled separately; reachability and actual field use remain
unknown. No local match suppresses an API-wide breaking change.

Provider drift also warns on qualified scalar JSON response declarations that
disagree with documented 200 schemas. This requires a unique method-specific
source witness and agreeing generated/source types; unsupported serialization,
status, media and schema shapes retain coverage limits. It does not establish
runtime converter output, full schemas, presence or nullability. Preparation
schema 29 rejects older bundles; regenerate them after this change.

## Reports and CI decisions

For a consumer repository, use the [GitHub Action](examples/reporting/github-action.md)
after checking out the application. It installs runtime tooling, runs the pipeline,
publishes Markdown/JSON evidence and enforces the gate. Baseline comparison is opt-in.
The consumer workflow is validated on self-hosted Ubuntu/WSL2 x86-64 runners.
GitHub-hosted runner validation remains pending. Pin a reviewed MAZE commit containing `action.yml`.

Overview shows investigation groups and compact source evidence. Detailed shows
all findings; debug adds check status, coverage and analyzer diagnostics. JSON retains
complete structured results. A group is an investigation subject, not proof of one
common cause. See [report examples](examples/reporting/README.md).

The staged pipeline shares preparation across logical, security and energy reports:

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/services --output /path/outside-source/maze-reports
```

Output must be outside candidate and baseline source trees. Separate jobs use
`prepare`, `analyze` and `gate`; see [pipeline examples](examples/reporting/README.md#separate-pipeline-jobs).

Errors and incomplete analysis fail the gate. Warnings pass under the default
policy; strict coverage is available with `run --require-complete-coverage` or
`gate --require-complete-coverage`.
Security and energy reports remain `NOT_IMPLEMENTED` with null metrics; the default
policy requires logical analysis. Missing, duplicate, contradictory or wrong-revision
reports fail validation. Identity checks do not authenticate reports.

Preparation uses **schema 29** and pillar reports **schema 4**. Changed source,
baseline, rules, analyzer code or tool identities require fresh preparation. Scoping
local findings preserves global topology, coupling and contract context.

## Advanced inputs and research integrations

- [Deployment evidence](examples/deployment/README.md): selected profiles, configuration, environment aliases and external contract ownership.
- [Java dependency inputs](examples/java-dependencies/README.md): explicit ordered, checksummed per-service classpaths.
- [Provider generation](examples/openapi/README.md): source-only AutoOAS and SmallRye with supplied compiled inputs.
- [Research integrations](examples/integrations/README.md): Code2DFD, microFreshener and labeled comparisons.
- [Java helper maintenance](tools/java/README.md): analyzer ownership, tool identities and supported grammar.

Optional engines retain their documented limits and failure states. Integration
agreement and hand-authored fixtures do not establish representative accuracy,
independent runtime ground truth, security or energy efficiency.

## Development

```bash
make setup
make check
```

`make check` runs Ruff, formatting, mypy, unit/integration/E2E tests and actionlint.
Install actionlint separately (`brew install actionlint` on macOS). Focused commands
are `make lint`, `make typecheck`, `make unit`, `make integration` and `make e2e`.
Tests use isolated fixtures and real analyzers; target applications are not executed.

| Package | Responsibility |
| --- | --- |
| `orchestrator/core` | Shared facts/results and feature packages for analysis, discovery, Java, communication, contracts, persistence, integrations and tooling |
| `orchestrator/logical_analysis` | Validators |
| `orchestrator/pipeline` | Preparation, artifact codecs, pillars and policy |
| `orchestrator/reporting` | Shared human report selection and terminal/Markdown rendering |
| `orchestrator/cli` | Native CLI options and execution |
| `orchestrator/evaluation` | Separate static evaluation and runtime experiment packages |

Built-in validators consume an explicit `AnalysisContext`; `validate(path)` and
existing `BaseValidator` subclasses remain supported. Native inputs load lazily;
prepared inputs use the immutable `ApplicationModel`. Reuse them with
`run_validators(checks, target, context=prepared.analysis_context())`. Preparation,
domain codecs and human report selection have separate owners. See the
[development package guide](examples/development/README.md) for ownership,
extension points, test organization and the complete Python import migration.

Local research documentation and papers are ignored. Public usage and boundaries
remain documented here and in the linked guides. Pending research and implementation
work is tracked in [the roadmap](https://github.com/SousaTrashBin/Maze/issues/35).

## Cleanup migration

- Replace `--debug` with `--view debug` in either CLI.
- Python import paths have moved without compatibility shims; use the
  [migration map](examples/development/README.md#python-import-migration).
  `ControllerLayeringValidator` lives in `logical_analysis.contracts.controller_layering`;
  `OpenApiSpecRepository` lives in `core.contracts.openapi_repository`.
- Use asynchronous `rest_facts(target)`; low-level `extract_rest` requires explicit services and JavaParser facts.
- Evaluation accepts manifest **3** and topology manifest **4**. Migrate older labels to explicit rationale, frameworks, findings and coverage. The `grpc` detector uses Buf, including both replica directions and explicit source-binding uncertainty.
- Regenerate prepared bundles after analyzer changes. The cleanup kept schema 22; current schema 29 requires new bundles. Historical reports retain their original analyzer identities.
