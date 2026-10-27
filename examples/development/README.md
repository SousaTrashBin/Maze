# Development package guide

MAZE groups Python code by responsibility, with feature packages inside each layer.
Static analysis does not execute target applications. Runtime experiments remain a
separate evaluation path. This reorganization changes ownership and import paths,
not detector coverage or research guarantees.

## Owners and extension points

| Package | Responsibility |
| --- | --- |
| `core/analysis` | Validator interfaces, invocation contexts, caches, settings and runner |
| `core/discovery` | Service roots, Maven declarations, selected configuration/deployment and resolution |
| `core/java` | Java source/classpath inputs, typed facts, decoding and serializer evidence |
| `core/communication` | HTTP operations, messaging, topology and direct-client resilience facts |
| `core/contracts` | Owned OpenAPI/protobuf evidence, offline generation and compatibility tool adapters |
| `core/persistence` | Database declarations and SQLite storage identities |
| `core/integrations` | Code2DFD, AutoOAS and microFreshener adapters |
| `core/tooling` | Checked processes, Semgrep, Java helper identities and shared tool failures |
| `core` shared modules | Application/result/coverage contracts, presentation evidence, rules and source identities |
| `logical_analysis` | Contract, graph and infrastructure validators; one shared registry |
| `reporting` | Human report selection, evidence grouping and terminal/Markdown renderers |
| `pipeline/preparation` | Extraction coordination, verified prepared records and fingerprints |
| `pipeline/artifacts` | Versioned preparation JSON and domain codecs |
| `pipeline` | Pillar execution, report publication and policy |
| `cli` | Native command configuration and execution |
| `evaluation/static` | Hand-labeled detector evaluation, comparisons and topology recovery |
| `evaluation/runtime` | Controlled runtime experiments and offline trace observations |

Add a logical check beside the related validators, consume an explicit
`AnalysisContext`, and return a typed `ValidationResult`. Register the check in
`logical_analysis.registry` and update the independently required inventory in
`core.analysis.checks`. The existing tests enforce agreement between both inventories.
Add scanner facts to the owning feature package, preserving coverage and failure
states. Persist new facts through preparation/artifact owners rather than passing
untyped dictionaries between layers.

Core and validators do not depend on CLI, reporting, pipeline or evaluation.
Reporting consumes core evidence; pipeline renderers reuse reporting without importing
CLI implementation. Feature code may use invocation caches and shared validator
interfaces, but does not depend on the analysis runner/context coordinator. Static
evaluation does not import runtime experiments. Architecture tests check these
boundaries, normal/relative/lazy imports, eager import cycles and package initializers.

`main.py` and package `__main__.py` files launch commands. Implementations live in
`cli.analysis`, `pipeline.cli`, `evaluation.cli` and `evaluation.runtime.experiment`.
Package initializers document ownership; import implementations from their owner.

## Tests and verification

[Performance controls and WSL measurements](performance.md) describe parallel
test workers, analyzer limits and reproducible timing commands.

Tests keep their `unit`, `integration` and `e2e` levels, then group by feature.
`tests/support` owns paths, analyzer environment, isolated application factories,
deployment manifests and validator doubles. Test suites do not import helpers from
other suites. Fixture sources stay under `tests/fixtures` and are not reorganized.

Run `make setup` after checkout or dependency/helper changes. During implementation,
use `make lint`, `make typecheck`, and the relevant test level; run `make check` before
handoff. Discovery uses `-t .` and package initializers, so nested test families are
collected with their full names. A focused example is:

```bash
uv run --locked --no-sync python -m unittest tests.unit.analysis.test_analysis_context -v
```

## Python import migration

Old import paths are removed without compatibility shims. Class names, validator
methods and command-line behavior remain unchanged. The package migration itself
kept preparation schema 22 and pillar schema 4; subsequent provider-response facts
advance preparation to 23. Regenerate older bundles and stale implementation
fingerprints. Pillar schema 4 and historical report identities remain unchanged.

Use explicit owners rather than previous convenience exports:

```python
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.context_validator import ContextValidator
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.java.models import JavaDto, JavaFacts
from orchestrator.core.results import ValidationResult
from orchestrator.core.tooling.errors import ScanError
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
```

| Previous convenience export | Canonical owner |
| --- | --- |
| `pipeline.prepare`, `pipeline.preparation.prepare` | `pipeline.preparation.coordinator` |
| `pipeline.PreparedAnalysis`, `pipeline.preparation.PreparedAnalysis` | `pipeline.preparation.models` |
| `pipeline.preparation.application_model` | `pipeline.preparation.models` |
| `pipeline.analyze` | `pipeline.analysis` |
| `pipeline.Pillar` | `pipeline.models` |
| `pipeline.DecisionPolicy` | `pipeline.policy` |
| `pipeline.preparation.fingerprint`, `rules_fingerprint`, `RULES` | `pipeline.preparation.identity` |
| `pipeline.preparation.contained` | `core.source` |
| `core.scanner.ScanError` | `core.tooling.errors` |
| Java types re-exported by `core.java_facts` | `core.java.models` |
| microFreshener types/constants re-exported by `core.microfreshener` | `core.integrations.microfreshener.models` |
| `core.code2dfd.source_identity`, `SNAPSHOT_IGNORED` | `core.source` |
| `logical_analysis.graph_analysis.base_graph.ServiceResolver` | `core.discovery.resolution` |
| `logical_analysis.graph_analysis.base_graph.UnresolvedCall` | `core.communication.topology` |
| Evaluation functions re-exported by `evaluation.__main__` | `evaluation.static.engine` |
| `pipeline.__main__.parser`, `execute`, `main` | `pipeline.cli` |
| `main.main` | `cli.analysis` |

All shorthand module paths above are relative to `orchestrator`, except root `main`.
The following table maps moved modules; symbols previously re-exported from those
modules use their direct owners above.

| Previous module | Canonical module |
| --- | --- |
| `orchestrator.cli.evidence` | `orchestrator.reporting.evidence` |
| `orchestrator.cli.explanations` | `orchestrator.reporting.explanations` |
| `orchestrator.cli.groups` | `orchestrator.reporting.grouping` |
| `orchestrator.cli.markdown` | `orchestrator.reporting.markdown` |
| `orchestrator.cli.reporting` | `orchestrator.reporting.terminal` |
| `orchestrator.cli.snippets` | `orchestrator.reporting.snippets` |
| `orchestrator.cli.view_model` | `orchestrator.reporting.view_model` |
| `orchestrator.core.autooas` | `orchestrator.core.integrations.autooas` |
| `orchestrator.core.base_validator` | `orchestrator.core.analysis.base_validator` |
| `orchestrator.core.buf_contracts` | `orchestrator.core.contracts.buf` |
| `orchestrator.core.cache` | `orchestrator.core.analysis.cache` |
| `orchestrator.core.checks` | `orchestrator.core.analysis.checks` |
| `orchestrator.core.code2dfd` | `orchestrator.core.integrations.code2dfd` |
| `orchestrator.core.compose` | `orchestrator.core.discovery.compose` |
| `orchestrator.core.config` | `orchestrator.core.discovery.config` |
| `orchestrator.core.context` | `orchestrator.core.analysis.context` |
| `orchestrator.core.context_validator` | `orchestrator.core.analysis.context_validator` |
| `orchestrator.core.contracts` | `orchestrator.core.contracts.openapi_repository` |
| `orchestrator.core.databases` | `orchestrator.core.persistence.databases` |
| `orchestrator.core.deployment` | `orchestrator.core.discovery.deployment` |
| `orchestrator.core.java_facts` | `orchestrator.core.java.extraction` |
| `orchestrator.core.java_inputs` | `orchestrator.core.java.inputs` |
| `orchestrator.core.java_protocol` | `orchestrator.core.java.protocol` |
| `orchestrator.core.java_tools` | `orchestrator.core.tooling.java_helpers` |
| `orchestrator.core.java_types` | `orchestrator.core.java.models` |
| `orchestrator.core.maven` | `orchestrator.core.discovery.maven` |
| `orchestrator.core.messaging` | `orchestrator.core.communication.messaging` |
| `orchestrator.core.microfreshener` | `orchestrator.core.integrations.microfreshener.adapter` |
| `orchestrator.core.microfreshener_protocol` | `orchestrator.core.integrations.microfreshener.protocol` |
| `orchestrator.core.microfreshener_types` | `orchestrator.core.integrations.microfreshener.models` |
| `orchestrator.core.models` | `orchestrator.core.results` |
| `orchestrator.core.oasdiff` | `orchestrator.core.contracts.oasdiff` |
| `orchestrator.core.openapi` | `orchestrator.core.contracts.openapi_schema` |
| `orchestrator.core.openapi_generation` | `orchestrator.core.contracts.generation` |
| `orchestrator.core.protobuf` | `orchestrator.core.contracts.protobuf` |
| `orchestrator.core.resilience` | `orchestrator.core.communication.resilience` |
| `orchestrator.core.resolution` | `orchestrator.core.discovery.resolution` |
| `orchestrator.core.rest` | `orchestrator.core.communication.http` |
| `orchestrator.core.runner` | `orchestrator.core.analysis.runner` |
| `orchestrator.core.scanner` | `orchestrator.core.tooling.semgrep` |
| `orchestrator.core.serialization` | `orchestrator.core.java.serialization` |
| `orchestrator.core.services` | `orchestrator.core.discovery.services` |
| `orchestrator.core.settings` | `orchestrator.core.analysis.settings` |
| `orchestrator.core.storage` | `orchestrator.core.persistence.sqlite` |
| `orchestrator.core.toolchain` | `orchestrator.core.tooling.toolchain` |
| `orchestrator.core.topology` | `orchestrator.core.communication.topology` |
| `orchestrator.evaluation.__main__` | `orchestrator.evaluation.cli` |
| `orchestrator.evaluation.comparison` | `orchestrator.evaluation.static.comparison` |
| `orchestrator.evaluation.engine` | `orchestrator.evaluation.static.engine` |
| `orchestrator.evaluation.manifest` | `orchestrator.evaluation.static.manifest` |
| `orchestrator.evaluation.results` | `orchestrator.evaluation.static.results` |
| `orchestrator.evaluation.runtime` | `orchestrator.evaluation.runtime.experiment` |
| `orchestrator.evaluation.topology` | `orchestrator.evaluation.static.topology` |
| `orchestrator.evaluation.traces` | `orchestrator.evaluation.runtime.traces` |
| `orchestrator.logical_analysis.contract_analysis.api_versioning` | `orchestrator.logical_analysis.contracts.api_versioning` |
| `orchestrator.logical_analysis.contract_analysis.base_contract` | `orchestrator.logical_analysis.contracts.base` |
| `orchestrator.logical_analysis.contract_analysis.buf_compatibility` | `orchestrator.logical_analysis.contracts.buf_compatibility` |
| `orchestrator.logical_analysis.contract_analysis.controller_layering` | `orchestrator.logical_analysis.contracts.controller_layering` |
| `orchestrator.logical_analysis.contract_analysis.dto_compatibility` | `orchestrator.logical_analysis.contracts.dto_compatibility` |
| `orchestrator.logical_analysis.contract_analysis.grpc_schema` | `orchestrator.logical_analysis.contracts.protobuf_declarations` |
| `orchestrator.logical_analysis.contract_analysis.json_schema` | `orchestrator.logical_analysis.contracts.json_validation` |
| `orchestrator.logical_analysis.contract_analysis.openapi_compatibility` | `orchestrator.logical_analysis.contracts.openapi_compatibility` |
| `orchestrator.logical_analysis.contract_analysis.openapi_diff` | `orchestrator.logical_analysis.contracts.openapi_diff` |
| `orchestrator.logical_analysis.contract_analysis.openapi_schema` | `orchestrator.logical_analysis.contracts.openapi_tooling` |
| `orchestrator.logical_analysis.contract_analysis.provider_spec_drift` | `orchestrator.logical_analysis.contracts.provider_spec_drift` |
| `orchestrator.logical_analysis.contract_analysis.request_compatibility` | `orchestrator.logical_analysis.contracts.request_compatibility` |
| `orchestrator.logical_analysis.contract_analysis.rest_compatibility` | `orchestrator.logical_analysis.contracts.rest_compatibility` |
| `orchestrator.logical_analysis.contract_analysis.wire_compatibility` | `orchestrator.logical_analysis.contracts.wire_compatibility` |
| `orchestrator.logical_analysis.graph_analysis.base_graph` | `orchestrator.logical_analysis.graph.base` |
| `orchestrator.logical_analysis.graph_analysis.chatty_calls` | `orchestrator.logical_analysis.graph.chatty_calls` |
| `orchestrator.logical_analysis.graph_analysis.cyclic_dependency` | `orchestrator.logical_analysis.graph.cyclic_dependency` |
| `orchestrator.logical_analysis.graph_analysis.hublike_dependency` | `orchestrator.logical_analysis.graph.hublike_dependency` |
| `orchestrator.logical_analysis.graph_analysis.message_chains` | `orchestrator.logical_analysis.graph.message_chains` |
| `orchestrator.logical_analysis.infra_analysis` | `orchestrator.logical_analysis.infrastructure` |
| `orchestrator.logical_analysis.infra_analysis.base_infra` | `orchestrator.logical_analysis.infrastructure.base` |
| `orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints` | `orchestrator.logical_analysis.infrastructure.hardcoded_endpoints` |
| `orchestrator.logical_analysis.infra_analysis.shared_libraries` | `orchestrator.logical_analysis.infrastructure.shared_libraries` |
| `orchestrator.logical_analysis.infra_analysis.shared_persistency` | `orchestrator.logical_analysis.infrastructure.shared_persistency` |
| `orchestrator.pipeline.__main__` | `orchestrator.pipeline.cli` |
| `orchestrator.pipeline.artifact_codecs` | `orchestrator.pipeline.artifacts.codecs` |
| `orchestrator.pipeline.artifacts` | `orchestrator.pipeline.artifacts.preparation` |
| `orchestrator.pipeline.identity` | `orchestrator.pipeline.preparation.identity` |
| `orchestrator.pipeline.java_dependencies` | `orchestrator.pipeline.preparation.java_dependencies` |
| `orchestrator.pipeline.preparation` | `orchestrator.pipeline.preparation.coordinator` |
| `orchestrator.pipeline.prepared` | `orchestrator.pipeline.preparation.models` |

Code2DFD headless protocol 2 now requires preparation schema 25; regenerate older bundles.
