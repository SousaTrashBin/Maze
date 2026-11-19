"""Human review guidance derived only from typed finding evidence and rule identities.

Original finding messages are displayed as observations, never parsed to infer
fields, roles, source locations, or grouping identities. Nothing here affects policy.
"""

from dataclasses import dataclass

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.presentation import ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, Violation
from orchestrator.reporting.grouping import IssueGroup


@dataclass(frozen=True, slots=True)
class ReviewExplanation:
    title: str
    consequence: str = ""
    review: str = ""
    uncertainty: str = ""


@dataclass(frozen=True, slots=True)
class ReportSummary:
    outcome: str
    counts: str
    limitations: str
    policy: str
    brief_limitations: str


def report_summary(report: AnalysisReport, group_count: int) -> ReportSummary:
    errors, warnings, infos = (
        sum(len(result.by_severity(severity)) for result in report.results) for severity in Severity
    )
    failures = sum(result.failure_reason is not None for result in report.results)
    skips = sum(result.skipped_reason is not None for result in report.results)
    gaps = sum(len(result.coverage) for result in report.results)
    raw = errors + warnings + infos
    return ReportSummary(
        "Analysis failed" if report.exit_code else "Analysis passed",
        f"{group_count} issue {'group' if group_count == 1 else 'groups'} · "
        f"{raw} {'finding' if raw == 1 else 'findings'} "
        f"({errors} {'error' if errors == 1 else 'errors'}, "
        f"{warnings} {'warning' if warnings == 1 else 'warnings'}, {infos} informational)",
        f"Coverage is partial: {failures} analyzer {'failure' if failures == 1 else 'failures'}, "
        f"{skips} skipped {'check' if skips == 1 else 'checks'}, "
        f"{gaps} coverage {'diagnostic' if gaps == 1 else 'diagnostics'}. See analysis limits below."
        if failures or skips or gaps
        else "Static checks only; no recorded coverage gaps."
        if report.results
        else "Analysis unavailable: no checks reported.",
        "Errors and analyzer failures affect the exit outcome; warnings and information do not. "
        "The pipeline gate also checks report integrity and configured coverage requirements.",
        "Coverage is partial. See --view detailed for limits."
        if failures or skips or gaps
        else "No checks reported. See --view detailed."
        if not report.results
        else "",
    )


COVERAGE_LABELS = {
    CoverageReason.UNSUPPORTED: "Unsupported constructs",
    CoverageReason.UNSUPPORTED_SOURCE: "Source without a supported extractor",
    CoverageReason.DYNAMIC_DESTINATION: "Unresolved destinations or paths",
    CoverageReason.MISSING_CONTRACT: "Contracts or comparisons unavailable",
    CoverageReason.MISSING_GENERATION_INPUT: "Reviewed provider generation inputs unavailable",
    CoverageReason.AMBIGUOUS_SERVICE: "Ambiguous service or operation identity",
    CoverageReason.UNKNOWN_SCHEMA: "Unresolved payload, media or routing evidence",
}


COVERAGE_REVIEW = {
    CoverageReason.MISSING_GENERATION_INPUT: "resolve provider sources and configuration; select --deployment-context when needed.",
    CoverageReason.MISSING_CONTRACT: "supply the owned provider contract or resolve provider generation inputs.",
}


def finding_scope(finding: Violation, check: str) -> str | None:
    if finding.line_number:
        return None
    if check == LogicalCheckId.OPENAPI_DIFF:
        return "API contract comparison"
    return {
        "Topology Graph": "service topology",
        "Multiple Services": "multiple services",
        "pom.xml (Multiple Modules)": "multiple modules",
    }.get(finding.file)


def _compact_openapi(group: IssueGroup) -> bool:
    return (
        group.check_id == LogicalCheckId.OPENAPI_DIFF
        and all(
            len(values := {e.value for e in group.entities if e.label == label}) == 1
            and bool(next(iter(values)))
            for label in ("Service", "Operation")
        )
        and not any(e.label == "Operation" and e.value == "document" for e in group.entities)
        and {e.value for e in group.entities if e.label == "Comparison"} == {"baseline → current"}
    )


def _compact_cycle(group: IssueGroup) -> bool:
    services = {e.items for e in group.entities if e.label == "Services"}
    paths = {e.value for e in group.entities if e.label == "Witness path"}
    return (
        group.check_id == LogicalCheckId.CYCLIC_DEPENDENCY
        and group.categories == ("dependency cycle",)
        and len(services) == 1
        and bool(next(iter(services)))
        and len(paths) == 1
        and bool(next(iter(paths)))
    )


def review_observations(group: IssueGroup, *, detailed: bool) -> tuple[Violation, ...]:
    """Omit only recognized boilerplate already explained by a structured title.

    Exact message matching removes display duplication; it never supplies facts.
    Unknown wording and missing/ambiguous subjects keep the original observation.
    """
    title = explain(group).title
    redundant = {
        (
            "maze:oasdiff-api-path-removed-without-deprecation",
            "OpenAPI compatibility: api path removed without deprecation",
        ),
        (
            "maze:oasdiff-api-operation-removed-without-deprecation",
            "OpenAPI compatibility: api operation removed without deprecation",
        ),
    }
    compact = not detailed and _compact_openapi(group)
    return tuple(
        f
        for f in group.findings
        if f.issue != title
        and not (
            not detailed
            and group.check_id == LogicalCheckId.HARDCODED_ENDPOINTS
            and f.presentation is not None
            and f.presentation.identity is not None
            and len(f.presentation.identity) == 5
            and f.presentation.identity[4] == "proven"
            and f.issue
            == f"Hardcoded destination coupling: outbound HTTP call uses {f.presentation.identity[3]}."
        )
        and not (
            not detailed
            and _compact_cycle(group)
            and f.issue
            == "Cyclic service dependency detected; this does not prove a runtime deadlock."
        )
        and not (
            compact
            and f.presentation is not None
            and f.presentation.category in group.categories
            and f.rule_id == "maze:oasdiff-" + f.presentation.category
            and group.categories
            and all(
                c
                in {
                    "api-path-removed-without-deprecation",
                    "api-operation-removed-without-deprecation",
                }
                for c in group.categories
            )
            and (f.rule_id, f.issue) in redundant
        )
    )


def review_entities(group: IssueGroup, *, detailed: bool = True) -> tuple[ReportEntity, ...]:
    """Place comparison sides together; keep unknown/custom entities intact."""
    if not detailed and group.identity[0] == "overview-destination":
        sites = sorted(
            {
                f"{f.file}:{f.line_number}:{f.presentation.identity[2]}"
                for f in group.findings
                if f.presentation and f.presentation.identity
            }
        )
        return (
            ReportEntity("Raw findings", str(len(group.findings))),
            ReportEntity("Source sites", str(len(sites))),
            *(ReportEntity("Destination", destination) for destination in group.identity[3:]),
            *(ReportEntity(f"Example site {i}", site) for i, site in enumerate(sites[:3], 1)),
            ReportEntity("Remaining sites", str(max(0, len(sites) - 3))),
        )
    if not detailed and group.identity[0] == "overview-chain":
        paths = sorted({e.value for e in group.entities if e.label == "Dependency path"})
        return (
            ReportEntity("Starting service", group.identity[1]),
            ReportEntity("Total paths", str(len(group.findings))),
            *(ReportEntity(f"Example path {i}", path) for i, path in enumerate(paths[:3], 1)),
            ReportEntity("Remaining paths", str(max(0, len(paths) - 3))),
        )
    if not detailed and group.identity[0] == "overview-hub":
        return (
            ReportEntity("Service", group.identity[1]),
            *(
                ReportEntity(
                    f"{f.presentation.category.split()[0].capitalize()} degree / threshold", e.value
                )
                for f in group.findings
                if f.presentation
                for e in f.presentation.entities
                if e.label == "Degree / threshold"
            ),
        )
    order = (
        "Consumer",
        "Producer",
        "Request",
        "Producer contracts",
        "Service",
        "Operation",
        "Baseline contracts",
        "Current contracts",
        "Before",
        "After",
        "RPC service",
        "Reference service",
        "Reference contracts",
        "Compared service",
        "Compared contracts",
        "Services",
        "Database",
        "Witness path",
        "Cycle",
        "Dependency path",
    )
    compact_rest = (
        not detailed
        and group.check_id == LogicalCheckId.REST_COMPATIBILITY
        and len(group.categories) == 1
        and group.categories[0] in {"request shape", "response shape"}
        and all(
            len(values := {e.value for e in group.entities if e.label == label}) == 1
            and bool(next(iter(values)))
            for label in ("Consumer", "Producer", "Request")
        )
    )
    compact_grpc = (
        not detailed
        and group.check_id == LogicalCheckId.GRPC_COMPATIBILITY
        and all(
            len(values := {e.value for e in group.entities if e.label == label}) == 1
            and bool(next(iter(values)))
            for label in ("RPC service", "Reference service", "Compared service")
        )
        and {e.value for e in group.entities if e.label == "Comparison"}
        in ({"replica; client/server roles unresolved"}, {"baseline → current"})
    )
    compact_openapi = not detailed and _compact_openapi(group)
    compact_cycle = not detailed and _compact_cycle(group)
    entities = []
    for entity in group.entities:
        if (
            not detailed
            and group.identity[0] == "overview-grpc-method"
            and entity.label
            in {
                "RPC method",
                "Reference declaration",
            }
        ):
            continue
        if compact_cycle:
            if entity.label == "Services" and len(entity.items) <= 2:
                # The title names all members only for one- and two-service components.
                continue
            if entity.label == "Witness path":
                entities.append(ReportEntity("Cycle", entity.value, entity.items))
                continue
        if compact_openapi:
            if entity.label in {"Service", "Operation", "Comparison"}:
                continue
            if entity.label in {"Baseline contracts", "Current contracts"}:
                label = "Before" if entity.label == "Baseline contracts" else "After"
                entities.append(ReportEntity(label, entity.value, entity.items))
                continue
        if compact_grpc:
            if entity.label in {
                "RPC service",
                "Reference service",
                "Compared service",
                "Comparison",
            }:
                continue
            if (
                entity.label == "Compared contracts"
                and len(entity.items) == 1
                and all(f.file == entity.items[0] for f in group.findings)
            ):
                # The primary diagnostic location already shows this sole contract.
                continue
        if compact_rest and entity.label in {"Consumer", "Producer", "Request", "Comparison"}:
            continue
        if compact_rest and entity.label == "Producer contracts":
            entities.append(ReportEntity("Contract", entity.value, entity.items))
            continue
        if entity.label == "Diagnostic location" and any(
            f.file == entity.value for f in group.findings
        ):
            continue
        if entity.label == "Comparison":
            label, value = {
                "consumer → producer": (
                    "Compared declarations",
                    "Consumer request and producer API",
                ),
                "producer → consumer response": (
                    "Compared declarations",
                    "Producer response and consumer expectation",
                ),
                "baseline → current": ("Direction", "Previous contract to updated contract"),
                "replica; client/server roles unresolved": (
                    "Roles",
                    "Client/server roles unresolved; schemas compared as replicas",
                ),
            }.get(entity.value, ("Comparison context", entity.value))
            entities.append(ReportEntity(label, value, entity.items))
        else:
            entities.append(entity)
    if not detailed and group.identity[0] == "overview-grpc-method":
        entities.append(
            ReportEntity(
                "RPC methods",
                ", ".join(sorted({e.value for e in group.entities if e.label == "RPC method"})),
            )
        )
    return tuple(
        sorted(
            entities,
            key=lambda e: (
                order.index(e.label) if e.label in order else len(order),
                e.label,
                e.value,
            ),
        )
    )


def _entity_value(group: IssueGroup, label: str) -> str:
    values = {entity.value for entity in group.entities if entity.label == label}
    return next(iter(values)) if len(values) == 1 else ""


def _entity_items(group: IssueGroup, label: str) -> tuple[str, ...]:
    values = {entity.items for entity in group.entities if entity.label == label}
    return next(iter(values)) if len(values) == 1 else ()


def _explain_rest_compatibility(group: IssueGroup, category: str) -> ReviewExplanation:
    if ReportEntity("Evidence", "conditional destination/path candidate") in group.entities:
        return ReviewExplanation(
            "Possible HTTP method mismatch"
            if category == "missing operation"
            else "Possible HTTP route mismatch",
            "Source declarations support a possible disagreement at the reported call site.",
            "Resolve destination alternatives and the symbolic path against the selected deployment and provider contracts.",
            "Candidates at one source call site are alternatives, not independent runtime failures. Effective routing and custom adapters remain unverified.",
        )
    consumer, producer, request = (
        _entity_value(group, "Consumer"),
        _entity_value(group, "Producer"),
        _entity_value(group, "Request"),
    )
    observation = "The consumer declaration differs from the producer API contract."
    if consumer and producer and request:
        if category in {"missing route", "missing operation"}:
            observation = f"{consumer} calls {request}, which {producer} does not declare."
        elif category == "request shape":
            observation = f"{consumer}'s request for {request} differs from {producer}'s contract."
        elif category == "response shape":
            observation = (
                f"{producer}'s response for {request} differs from what {consumer} expects."
            )
        elif category in {"required query parameter", "required header parameter"}:
            kind = "query" if category == "required query parameter" else "header"
            observation = f"{consumer}'s {request} omits a {kind} parameter required by {producer}."
    title = {
        "missing route": "Possible HTTP route mismatch",
        "missing operation": "Possible HTTP method mismatch",
        "request shape": observation,
        "response shape": observation,
        "required query parameter": "Required query parameter not declared by consumer",
        "required header parameter": "Required header not declared by consumer",
    }.get(category, "Consumer and provider declarations differ")
    review = {
        "missing route": "Check the call path and producer contract, including gateway rewrites and API versions.",
        "missing operation": "Check the HTTP method and route against the deployed API version and any adapter.",
        "request shape": "Compare the declared request with the producer schema. Check whether serialization or an adapter changes the payload.",
        "response shape": "Compare the producer response with the consumer type. Check status/media selection, deserialization and adapters.",
        "required query parameter": "Check whether an interceptor or client adapter supplies the required query parameter.",
        "required header parameter": "Check whether an interceptor or client adapter supplies the required header.",
    }.get(
        category,
        "Compare the consumer declaration with the producer contract and any intervening adapter.",
    )
    return ReviewExplanation(
        title,
        observation,
        review,
        "Runtime payloads and custom adapter behavior are unverified."
        + (
            " Consumer/provider identities or the operation are unavailable."
            if not (consumer and producer and request)
            else ""
        ),
    )


def _explain_grpc_compatibility(
    group: IssueGroup, category: str, service: str
) -> ReviewExplanation:
    rpc = _entity_value(group, "RPC service")
    reference, compared = (
        _entity_value(group, "Reference service"),
        _entity_value(group, "Compared service"),
    )
    if group.identity[0] == "overview-grpc-method":
        methods = "a method" if len(group.findings) == 1 else "methods"
        return ReviewExplanation(
            f"{reference} declares {methods} absent from {compared} for {rpc} "
            "(client/server roles unresolved).",
            review="Compare both RPC contracts and verify the intended client/server roles.",
        )
    if _entity_value(group, "Comparison") == "source-bound client → provider":
        method = _entity_value(group, "RPC method")
        producer = _entity_value(group, "Producer")
        return ReviewExplanation(
            f"Source call requires {method}, absent from {producer}'s contract.",
            "The selected provider contract lacks an operation referenced by the client.",
            "Compare the client call and provider contract, then review the selected configuration.",
            "Runtime invocation and availability remain unverified.",
        )
    baseline = _entity_value(group, "Comparison") == "baseline → current"
    replica = _entity_value(group, "Comparison") == "replica; client/server roles unresolved"
    if category == "RPC service removal" and rpc and service:
        title = f"{service}'s updated gRPC contract removes {rpc}."
    elif rpc and reference and compared:
        title = (
            f"{compared}'s updated gRPC schema for {rpc} differs from the baseline."
            if baseline
            else f"{reference} and {compared} declare different gRPC schemas for {rpc}."
        )
    else:
        title = "The compared gRPC schemas disagree."
    if replica:
        title = "gRPC replica contract disagreement (client/server roles unresolved): " + title
    return ReviewExplanation(
        title,
        "Clients using the affected schema elements may need changes.",
        "Compare both contracts and the intended client/server types. Check compatibility rules and migration order.",
        "Client/server bindings are not established by schema comparison."
        + (
            " The RPC service or compared service identities were not retained."
            if not (rpc and reference and compared) and category != "RPC service removal"
            else ""
        )
        + (
            " The structured diagnostic does not identify an RPC operation."
            if any(c.startswith("RPC_") for c in group.categories)
            else ""
        ),
    )


def _explain_openapi_diff(group: IssueGroup, service: str) -> ReviewExplanation:
    operation = _entity_value(group, "Operation")
    removed = bool(group.categories) and all(
        c in {"api-path-removed-without-deprecation", "api-operation-removed-without-deprecation"}
        for c in group.categories
    )
    title = "The updated API contract differs from the baseline compatibility rules."
    if operation and operation != "document":
        title = (
            f"{service or 'The service'}'s updated API contract removes {operation}."
            if removed
            else f"{service or 'The service'}'s updated contract changes compatibility for {operation}."
        )
    return ReviewExplanation(
        title,
        "Consumers relying on the previous contract may need changes.",
        "Compare the contracts and consumer use. Check versioning, deprecation and migration plans.",
        "The comparison does not show which consumers use the changed operation."
        + (
            " No operation identity was retained; the finding may concern the document as a whole."
            if not operation or operation == "document"
            else ""
        ),
    )


def _explain_cyclic_dependency(group: IssueGroup) -> ReviewExplanation:
    services = _entity_items(group, "Services")
    title = (
        f"{' and '.join(services)} form a dependency cycle."
        if len(services) == 2
        else "A service depends on itself."
        if len(services) == 1
        else "Services form a dependency cycle."
    )
    return ReviewExplanation(
        title,
        "Circular dependencies can couple changes and complicate failure handling.",
        "Follow the witness path and verify each dependency. Check whether callbacks or orchestration make the cycle intentional.",
        "The graph contains possible dependencies; it does not prove execution order or a runtime deadlock.",
    )


def _explain_shared_persistency(group: IssueGroup) -> ReviewExplanation:
    services = _entity_items(group, "Services")
    title = (
        f"{' and '.join(services)} reference the same database."
        if len(services) == 2
        else "Multiple services reference the same database."
    )
    return ReviewExplanation(
        title,
        "Shared data ownership can couple schema changes and service releases.",
        "Check table ownership, schema isolation and credentials. Coordinate migrations before changing intentional sharing.",
        "Connection references do not establish shared tables, concurrent writes or corruption.",
    )


def _explain_hublike_dependency(category: str, service: str) -> ReviewExplanation:
    outgoing = category == "outgoing degree"
    return ReviewExplanation(
        f"{service or 'A service'} reaches the {'outgoing' if outgoing else 'incoming'} dependency threshold.",
        "Many dependencies can widen the scope of coordinated changes.",
        "Review the peers and service responsibilities.",
        "Dependency degree does not establish traffic, latency or a runtime bottleneck.",
    )


def _explain_message_chains() -> ReviewExplanation:
    return ReviewExplanation(
        "Dependency path reaches the service-count threshold",
        "A chain of dependencies may require coordinated failure handling.",
        "Check each dependency and whether the same request uses it. Review service boundaries and timeout ownership.",
        "A static dependency path is not a request trace; execution order and latency are unknown.",
    )


def _explain_chatty_calls(group: IssueGroup) -> ReviewExplanation:
    consumer, destination = _entity_value(group, "Consumer"), _entity_value(group, "Destination")
    return ReviewExplanation(
        f"{consumer} calls {destination} inside a loop."
        if consumer and destination
        else "An HTTP call appears inside a loop.",
        "The loop may send repeated requests when it executes.",
        "Check the loop bounds and call placement. Consider batching, caching or intentional per-item requests.",
        "Iteration count, execution frequency and energy cost are unknown.",
    )


def _explain_endpoints(group: IssueGroup) -> ReviewExplanation:
    kinds = {
        f.presentation.identity[4]
        if f.presentation and f.presentation.identity and len(f.presentation.identity) == 5
        else None
        for f in group.findings
    }
    destinations = (
        group.identity[3:]
        if group.identity[0] == "overview-destination"
        else tuple(sorted({e.value for e in group.entities if e.label == "Destination"}))
    )
    title = "Literal HTTP destination"
    review = "Check the source and all reported alternatives against the selected deployment."
    uncertainty = (
        "A literal address alone does not establish harmful coupling, runtime reachability, "
        "deployed ownership or intent."
    )
    if kinds == {"nginx-routing"}:
        title = "Literal proxy destination"
        review = (
            "Review the proxy route, upstream and path/port changes against "
            "the selected deployment."
        )
        uncertainty = "This routing declaration does not establish an application call, runtime reachability or intent."
    elif kinds == {"kubernetes-environment"}:
        title = "Literal deployment destination"
        review = (
            "Check the selected workload and environment value against the intended deployment."
        )
        uncertainty = "This configuration declaration does not establish an application call, runtime reachability or intent."
    elif kinds == {"initializer_candidate"}:
        title = "Possible destination from mutable initializer"
        review = (
            "Trace assignments and resolve all reported alternatives before changing a destination."
        )
        uncertainty = "The mutable initializer is unproven as the call destination; runtime use and intent remain unknown."
    return ReviewExplanation(
        title + ": " + (", ".join(destinations) if destinations else group.title),
        "A literal destination can couple this declaration to a deployment.",
        review,
        uncertainty,
    )


def explain(group: IssueGroup) -> ReviewExplanation:
    """Use exact structured entities, falling back when a subject is unavailable.

    Conflicting values are not combined into an invented subject. Rule-specific
    differences remain in overview; original observations and entities remain in full views.
    """
    category = group.categories[0] if len(group.categories) == 1 else ""
    check = group.check_id
    service = _entity_value(group, "Service")
    if check == LogicalCheckId.HARDCODED_ENDPOINTS:
        return _explain_endpoints(group)
    if check == LogicalCheckId.REST_COMPATIBILITY:
        return _explain_rest_compatibility(group, category)
    if check == LogicalCheckId.GRPC_COMPATIBILITY:
        return _explain_grpc_compatibility(group, category, service)
    if check == LogicalCheckId.OPENAPI_DIFF:
        return _explain_openapi_diff(group, service)
    if check == LogicalCheckId.CYCLIC_DEPENDENCY:
        return _explain_cyclic_dependency(group)
    if check == LogicalCheckId.SHARED_PERSISTENCY:
        return _explain_shared_persistency(group)
    if check == LogicalCheckId.HUBLIKE_DEPENDENCY:
        explanation = _explain_hublike_dependency(category, service)
        if group.identity[0] == "overview-hub":
            return ReviewExplanation(
                f"{service or group.identity[1]} reaches a dependency-degree threshold.",
                explanation.consequence,
                explanation.review,
                explanation.uncertainty,
            )
        return explanation
    if check == LogicalCheckId.MESSAGE_CHAINS:
        explanation = _explain_message_chains()
        if group.identity[0] == "overview-chain":
            return ReviewExplanation(
                f"{group.identity[1]} starts {len(group.findings)} structural dependency paths.",
                explanation.consequence,
                explanation.review,
                explanation.uncertainty,
            )
        return explanation
    if check == LogicalCheckId.CHATTY_CALLS:
        return _explain_chatty_calls(group)
    guidance: dict[str, tuple[str, str, str]] = {
        LogicalCheckId.NO_HEALTH_CHECK: (
            "The service declares no health-check library and no container health check.",
            "Check how unavailable instances are detected and restarted.",
            "Health probes configured outside the repository are not visible.",
        ),
        LogicalCheckId.LOCAL_LOGGING: (
            "No log-shipping library or log collector is declared for the service.",
            "Check whether its logs reach a shared, searchable store.",
            "Platform log collection outside the repository is not visible.",
        ),
        LogicalCheckId.INSUFFICIENT_MONITORING: (
            "The service declares no metrics or tracing library and no scrape target.",
            "Check whether its performance and failures are tracked.",
            "Agents attached at deployment time are not visible in dependencies.",
        ),
        LogicalCheckId.TIMEOUTS: (
            "The service fixes timeout values and declares no circuit breaker.",
            "Check that each value is tuned and that repeated failures are bounded.",
            "Only literal values in source and application configuration are found.",
        ),
        LogicalCheckId.MICROSERVICE_GREEDY: (
            "The service holds far fewer artifacts in one layer than the others.",
            "Check whether it is too small to justify its own deployment.",
            "Artifact counts come from annotations and file types, not from the business domain.",
        ),
        LogicalCheckId.ESB_USAGE: (
            "A service links to nearly all others in both directions, like an enterprise service bus.",
            "Check whether it relays calls that services could make directly.",
            "Source edges are possible dependencies; runtime traffic is not measured.",
        ),
        LogicalCheckId.TOO_MANY_STANDARDS: (
            "Several framework standards are used within one layer across services.",
            "Check whether the variety is intentional for each service.",
            "Only recognized Maven dependencies and detected frameworks are counted.",
        ),
        LogicalCheckId.WRONG_CUTS: (
            "The service holds an outlying share of one technical layer's artifacts.",
            "Check whether services are split by business capability rather than by layer.",
            "Artifact counts come from annotations and file types, not from the business domain.",
        ),
        LogicalCheckId.SERVICE_INTIMACY: (
            "The service uses a database shared with another service besides its own.",
            "Check which service owns the shared data and whether an API should mediate access.",
            "Database ownership is inferred from captured datasource declarations.",
        ),
        LogicalCheckId.MANUAL_CONFIGURATION: (
            "The service has configuration but no configuration-management library.",
            "Check how configuration is supplied in each environment.",
            "Platform-level configuration, such as environment injection, is not visible in dependencies.",
        ),
        LogicalCheckId.MULTIPLE_INSTANCES_PER_HOST: (
            "No service declares its own container image or orchestration workload.",
            "Check how services are packaged and isolated when deployed.",
            "Deployment declarations outside the repository are not visible.",
        ),
        LogicalCheckId.OBSERVABILITY_DECLARATIONS: (
            "The captured source declares file logging or a local Prometheus scrape target.",
            "Review the configuration location, selected deployment and declared target.",
            "Effective runtime logging, collection and monitoring remain unverified.",
        ),
        LogicalCheckId.SHARED_LIBRARIES: (
            "Shared libraries can couple module changes.",
            "Review the artifact's role, versioning and release independence.",
            "Modules may be libraries rather than services; API compatibility is not established.",
        ),
        LogicalCheckId.API_VERSIONING: (
            "Consumers may need an explicit strategy for API evolution.",
            "Check routes against the intended policy, including header, media-type or gateway versioning.",
            "Route declarations alone do not show the complete versioning strategy.",
        ),
        LogicalCheckId.OPENAPI_TOOLING: (
            "Contract generation may rely on tooling outside this module.",
            "Check the manifest, inherited dependencies and supplied contracts before adding tooling.",
            "External parents and transitive dependencies are not resolved; this does not prove an API contract is missing.",
        ),
        LogicalCheckId.PROTOBUF_DECLARATIONS: (
            "Implicit protobuf settings can make generated interfaces harder to maintain.",
            "Check the declaration's intended syntax, package and Java generation settings.",
            "These declaration checks do not establish cross-service incompatibility.",
        ),
        LogicalCheckId.JSON_VALIDATION: (
            "The parameter has no declared cascaded validation annotation.",
            "Check the parameter's constraints and any explicit or custom validation before adding an annotation.",
            "Runtime validation behavior is unverified.",
        ),
        LogicalCheckId.CONTROLLER_LAYERING: (
            "Direct persistence access can couple controller and storage responsibilities.",
            "Review the repository field and intended layering.",
            "A repository field does not prove CRUD-oriented service decomposition.",
        ),
        LogicalCheckId.CLIENT_RESILIENCE: (
            "The direct client has no declared timeout or circuit breaker in the supported configuration.",
            "Check the client configuration and any protection supplied outside this declaration.",
            "Source declarations do not establish effective runtime protection or failure handling.",
        ),
        LogicalCheckId.PROVIDER_SPEC_DRIFT: (
            "The provider's source declaration differs from its API documentation.",
            "Compare the provider declaration and documented operation, including response types and adapters.",
            "Source-derived and documented contracts do not establish deployed behavior.",
        ),
        LogicalCheckId.CI_DECLARATIONS: (
            "No recognized local CI declaration was found.",
            "Check who owns the external pipeline before adding a local declaration.",
            "Local files do not establish hosted pipeline execution or success.",
        ),
        LogicalCheckId.GATEWAY_DECLARATIONS: (
            "No recognized local gateway declaration was found.",
            "Check whether the application needs a gateway or uses external routing.",
            "Local declarations do not establish deployed routing.",
        ),
        LogicalCheckId.HEALTH_DECLARATIONS: (
            "A selected container health check is absent or disabled.",
            "Review the reported check and container, and whether this check is appropriate for the workload.",
            "Health declarations do not establish endpoint correctness or runtime health.",
        ),
        LogicalCheckId.SERVICE_SIZE: (
            "The service's Java source size falls outside the configured relative-size thresholds.",
            "Review the complete measured population and service responsibilities before changing boundaries.",
            "Source size does not establish workload, architectural harm or energy use.",
        ),
    }
    if check in guidance:
        consequence, review, uncertainty = guidance[check]
        title = group.title
        if check == LogicalCheckId.JSON_VALIDATION:
            title = "No cascaded validation annotation declared"
            if _entity_value(group, "Body kind") == "scalar collection (declared type)":
                review = "Review element-content, collection-size and business-ID constraints before adding an annotation."
                uncertainty = "Cascading alone does not impose collection size or scalar-element constraints. Declared type spellings and runtime validation remain unverified."
        if check == LogicalCheckId.SHARED_LIBRARIES and _entity_value(group, "Artifact"):
            title = f"Multiple modules depend on the repository-local library {_entity_value(group, 'Artifact')}."
        return ReviewExplanation(title, consequence, review, uncertainty)
    return ReviewExplanation(
        group.title,
        review="Review the source evidence and rule in the application context.",
        uncertainty="No structured context is available for more specific guidance."
        if not group.entities
        else "",
    )
