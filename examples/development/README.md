# Development ownership

MAZE captures a checkout once and finalizes an `ApplicationModel` before running checks. Validators and report renderers must work after the original and temporary captured directories are unavailable.

| Package | Responsibility |
| --- | --- |
| core/capture | Input capture, content identity and temporary materialization |
| core/discovery | Static service, module, configuration and deployment parsing |
| core/java, communication, contracts, persistence | Typed facts and source analyzers |
| core/energy, energy_analysis | Static per-request work profiles, calibration and baseline comparisons |
| core/analysis | Model-only validator interface, registry helpers, settings and runner |
| logical_analysis | Logical validators consuming the application model |
| pipeline/ingestion | Source extraction and immutable model assembly |
| pipeline | Three pillar reports, typed decision and single run command |
| reporting | Shared terminal/Markdown presentation and retained source evidence |
| evaluation/static | Fixed-stack labeled finding and topology evaluation |

Add facts to the existing application model and populate them during ingestion. Add checks to the logical registry and independent expected-check inventory. Keep errors, cancellation and coverage explicit. Parse untyped dictionaries only at external boundaries; internal results remain typed.

Run `make setup` after dependency/helper changes, focused checks during implementation, and `make check` before handoff. Do not introduce target compilation, dependency resolution, code generation or endpoint execution. MAZE's own Java analyzer helper is compiled during setup.

There are no path-based validator compatibility interfaces, prepared-model replay or alternate extraction modes. Tests should exercise source facts and externally observable findings, not retired orchestration mechanics.

## Model authority and preservation

The [ApplicationModel definition](../../orchestrator/core/application.py) gives
the current field inventory. Use the evidence owners below when adding or
consolidating fields.

| Representation | Authority | Preserve the distinction |
| --- | --- | --- |
| JavaAnalysisInputs / JavaFacts | Owned/resolution-only identities and decoded source-qualified Java types, methods and sites | Source qualification occurs during ingestion; these retained evidence records are not an unvalidated JSON cache or a universal AST. |
| RestExtraction | Normalized calls, DTOs, clients, payloads, loops and coverage | Normalization does not replace all native method/serializer/position evidence. |
| provider_endpoints / rest.endpoints | Effective qualified inventory / independent native endpoint evidence | Provider drift needs native corroboration; declared documents cannot witness their own runtime registration. |
| ContractDocument / GeneratedContract / contract_facts | Declared docs / source-derived analysis contracts / effective selection | Keep candidate and baseline origins, uncertainty and independent decoded JSON copies. |
| ProjectInventory / MavenModule | Application/library/aggregator/unknown roles and local source closure / static build declarations | Build files do not establish deployment or resolve external dependencies. |
| ProtoBundle / BufFacts / ProtoDeclarationFact | Bounded native parsing / qualified descriptors and compatibility / declaration hygiene | Proto2/edition hygiene does not imply native grammar support; imports and compatibility remain explicit. |
| ServiceCall / DeploymentContext / ArchitectureExtraction | Possible application calls / selected static context / retained engine relationship evidence | Deployment, storage and unqualified engine relationships do not automatically become call edges. |
| Failures / coverage / identity | Completion truth / bounded support / captured source-rule-tool provenance | A clean independent check cannot conceal failed ingestion, and repeated independent gaps must not be blindly deduplicated. |

`java`, `java_inputs` and `protobuf` currently have retained evidence/test uses rather than direct pillar readers; preserve them until an explicitly assigned change establishes their disposition. Candidate ingestion acquires version-bounded Feign/Quarkus resilience once. The model-only core check warns only when response timeout and circuit breaker are both proven absent; unknown clients/configuration retain coverage. Security remains unavailable. Energy compares baseline and candidate work using retained model facts. P07-03 removed disconnected source-link discovery and remote URL metadata. Source paths/excerpts remain readable; optional Git metadata is limited to revision provenance.

ApplicationModel copies and freezes source_files, source_hashes, tool_versions and both levels of configuration at construction (P03-02), including dictionaries supplied through caller-owned read-only views. Ingestion supplies source_hashes directly from captured bytes, including inputs without usable text excerpts; hashes do not imply complete analysis. Ingestion owns candidate/baseline contract acquisition coverage; contract_facts forwards the selected stored tuple without synthesizing or deduplicating generation issues (P03-03). Declared-preferred evolution and generated-preferred supported REST keep independent source origins. Baseline ingestion retains independently qualified contracts and Buf descriptors through a private projection (P03-04); Semgrep, application topology and persistence run for the candidate only. Keep canonical JSON strings and independent decode copies; introduce no schema engine or mutable model graph. Pillars and renderers consume finalized facts without discovering files or consulting host environment.

P09-02 removes the unconsumed Python helpers `architecture_from_dict`,
`verify_binding_agreement`, and `verify_resilience` without aliases or re-exports.
Keep `parse_engine_output`, source qualification, `verify_architecture` and
`verify_serializers`: their malformed/forged-evidence controls remain useful.
`extract_resilience` now supplies typed candidate model facts once during ingestion.
Its bounded source tests remain; validators never reopen target files.
