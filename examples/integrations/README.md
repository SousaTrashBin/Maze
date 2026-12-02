# Source analyzers and static evaluation

MAZE uses one fixed source-analysis stack. Semgrep supplies bounded source matches,
JavaParser supplies Java declarations and call/type evidence, Code2DFD supplies
qualified architecture evidence, and AutoOAS supplies source-derived provider
contracts. oasdiff and Buf compare captured contract documents/descriptors.
All source extraction happens during ingestion; logical checks reuse the resulting
application model. Target builds, code generation, bytecode, and endpoint calls
are not inputs to this flow.

Install MAZE's locked analyzer tooling with `make setup`. Setup compiles MAZE's
Java helper and AutoOAS itself; it never compiles a target application.
Analyzer versions/checksums live in `toolchain.lock.json`. Missing tools, malformed
output, timeouts, and cancellation remain failures or explicit incomplete evidence.
Security analysis is unavailable. MAZE's separate advisory energy report
compares work per request against a baseline and can apply optional benchmark
calibration. See [energy report semantics](../reporting/README.md#energy-and-security).

Run independently labeled static fragments through the same model pipeline:

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-cross-service.json
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/topology/manifest.json \
  --output /tmp/maze-topology.json
```

Outputs must be outside the dataset. Manifest 3 records expected findings and
coverage; manifest 4 adds owned dependency and unresolved-location labels.
Evaluation report schema 3 retains per-case findings, coverage, timing, source and
analyzer identities, and topology recovery counts where labeled. Analyzer failures
are incomplete cases rather than false negatives. Partial coverage suppresses
aggregate precision/recall. Finding, coverage, or topology mismatches produce a
nonzero command result.

These hand-authored fragments are regression evidence. They do not establish
representative accuracy, runtime correctness, energy estimates, or a performance
ranking. Dynamic ground-truth collection is maintained outside this repository.

Version-bounded direct resilience extraction feeds the model-only core check.
Both timeout and circuit breaker must be proven absent for a warning; unknown
versions, configuration, annotations and transports retain coverage. The repository list and OTel collector under
[examples/evaluation](../evaluation/) are retained provenance outside normal
scanning; MAZE does not fetch those repositories or start trace collection.


## Supporting declaration and size checks

The default [logical check inventory](../../orchestrator/core/analysis/checks.py)
contains 13 core checks and 20 supporting checks. The core covers contracts,
service dependencies and infrastructure. Supporting checks cover declarations,
observability, service size and architectural smell candidates. Every check uses
facts captured during ingestion. Reports explain any checks the scan had to skip.

| Check | Source evidence and unit | Bounds |
| --- | --- | --- |
| `infra.ci_declarations` | Direct `.github/workflows/*.yml`/`*.yaml`, root GitLab CI and root `Jenkinsfile`; declaration file/line witnesses | Bounded job/command structure only. Malformed or externally composed declarations retain coverage; no script/include execution or hosted-success claim. |
| `infra.gateway_declarations` | Nginx build-connected destinations, Spring Gateway configuration and `RouteLocator` `@Bean` methods, `@EnableZuulProxy`/`@EnableZuulServer` annotations, selected routing relationships and local Ingress declarations | Routing declarations do not establish application calls or selected runtime behavior. Missing local gateways are review candidates; a gateway is not mandatory. |
| `infra.health_declarations` | Selected source-owned Compose/Docker container health declarations and separate Kubernetes liveness/readiness/startup probes | Disabled, absent, declared and unknown states remain distinct. Image ancestry, overrides and exact container ownership matter; sidecars do not supply application probes. No commands or endpoints are executed. |
| `infra.service_size` | Owned conventional production Java physical code-token lines and source-file counts | Shared/test/vendor/known generated inputs are excluded from this metric; ambiguity retains coverage. At least two fully measurable application services and a complete nonzero population are required. |

Only direct workflow YAML is captured from the otherwise excluded `.github`
tree. Declaration reports publish safe identities/witnesses, not full CI/probe
commands, environment values or remote include URLs. A valid sibling declaration
can remain visible while malformed siblings retain uncertainty. Effective Compose
health overrides supersede obsolete interpolation gaps; unavailable effective
values remain unknown. Docker health metadata does not substitute for Kubernetes
probes. Missing source spans use line zero rather than guessed positions.

Size counting uses the pinned JavaParser token range, including physical lines
inside multiline literals. Whole-file generation markers can exclude generated
files; member/ambiguous markers retain uncertainty. Production paths outside
`src/main/java` remain unsupported for this metric. Known excluded path segments
are `test`, `tests`, `vendor`, `vendored`, `third_party`, `third-party`, `generated`,
`generated-sources` and `gen`; these exclusions do not filter other analyses.

Mega-service smell candidates exceed 39% of measured application code lines.
Nano-service smell candidates have both lines below floor(0.5 × average lines)
and file counts below floor(0.5 × average files). Reports expose per-service
measurements, counted/excluded inputs, population, totals and thresholds. The
labels are MARS-inspired, but this metric/population differs from MARS extraction;
counts are not interchangeable. There are no size-threshold options or service-name
blacklists. Candidate counts are not precision/recall, runtime health or energy
measurements. Unknown inputs and unjudged source cases remain unscored.

## Analysis behavior notes

Capture supports UTF-8 and legacy ISO-8859-1 `.properties` text while fingerprinting
the original bytes. Recognized binary documents, JKS keystores, BSON dumps and editor
swaps are excluded from source analysis. Unreadable files that an analyzer reads remain
explicit failures; other undecodable assets (web assets, broker or database state) and
Swagger/OpenAPI 2 documents are reported as coverage gaps, and archives are skipped.

Analysis uses up to four analyzer workers, bounded by available CPUs;
`MAZE_ANALYZER_WORKERS=1` selects serial execution. Input selection is specific to each
analyzer. Captured paths and Maven evidence are reused within a run, JavaParser jobs
with no owned Java sources are omitted, and Code2DFD reuses a per-extraction path/text
inventory. No inventory is reused between runs.

For qualified Java Quarkus gRPC clients, MAZE compares observed calls with the selected
local provider's declared operations. Ambiguous source roles or configuration retain
replica comparisons and coverage limits. Buf payload and baseline compatibility
comparisons are separate.

REST method comparison covers RestTemplate, OpenFeign, injected Quarkus REST clients,
and source-qualified Spring RestClient/WebClient request chains. For fluent clients,
MAZE compares GET, POST, PUT, PATCH and DELETE from complete literal URLs or
identifiable URI template segments. RestClient requires a response terminal after
`retrieve()` or a direct `exchange()` call. WebClient evidence describes a request
declaration; subscription remains unverified.

Spring HTTP Service Interfaces are compared when explicit `@ImportHttpServices` class
registrations have a configured group base URL, or a source-visible
`HttpServiceProxyFactory` binds an interface to a known client. Runtime URL/method
overrides, custom builders, inherited HTTP Service mappings and package scanning retain
coverage gaps. These additions compare methods and routes while payload conversion
remains unresolved.

JSON-body warnings report missing cascaded-validation annotations; manual guards and
useful DTO constraints are not inferred. Scalar-collection guidance calls out element
and size constraints separately. OpenAPI-tooling absence applies to application
modules: proven libraries are excluded, while unresolved ownership retains a qualified
observation and coverage gap. Conditional REST method candidates at the same known call
site are grouped in the overview; JSON and detailed evidence retain every alternative.

Earlier MAZE versions offered a native CLI, prepared-bundle replay, scenario matrices,
extraction variants, target build/classpath/generator inputs, remote configuration
materialization and runtime pilots. These were removed; regenerate old results with the
single `run` command.
