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


ENDPOINT_REVIEW_NOTE = (
    "Literal addresses are coupling candidates. Service DNS and deliberate routing may be "
    "intentional; resolve all alternatives against the selected deployment."
)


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
        f"Analysis completeness: partial — {failures} analyzer {'failure' if failures == 1 else 'failures'}, "
        f"{skips} skipped {'check' if skips == 1 else 'checks'}, "
        f"{gaps} coverage {'diagnostic' if gaps == 1 else 'diagnostics'}. See analysis limits below."
        if failures or skips or gaps
        else "Bounded static checks only; no recorded coverage gaps."
        if report.results
        else "Analysis completeness: partial — no checks reported.",
        "Errors and analyzer failures affect the exit outcome; warnings and information do not. "
        "The pipeline gate also checks report integrity and configured coverage requirements.",
        "Analysis: partial. See --view detailed for coverage."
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
    consumer, producer, request = (
        _entity_value(group, "Consumer"),
        _entity_value(group, "Producer"),
        _entity_value(group, "Request"),
    )
    title = "The consumer declaration differs from the producer API contract."
    if consumer and producer and request:
        if category in {"missing route", "missing operation"}:
            title = f"{consumer} calls {request}, which {producer} does not declare."
        elif category == "request shape":
            title = f"{consumer}'s request for {request} differs from {producer}'s contract."
        elif category == "response shape":
            title = f"{producer}'s response for {request} differs from what {consumer} expects."
        elif category in {"required query parameter", "required header parameter"}:
            kind = "query" if category == "required query parameter" else "header"
            title = f"{consumer}'s {request} omits a {kind} parameter required by {producer}."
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
        "The producer may reject the request, or the consumer may not handle the response as declared."
        if category
        not in {"request shape", "required query parameter", "required header parameter"}
        else "The producer may reject a request that follows this declaration.",
        review,
        "Static declarations do not establish the payload sent at runtime or the behavior of custom adapters."
        + (
            " Consumer/producer identities or the operation were not retained."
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
    baseline = _entity_value(group, "Comparison") == "baseline → current"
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
    return ReviewExplanation(
        title,
        "Clients using the affected schema elements may lose compatibility; the rule identifies the kind of disagreement.",
        "Compare both contracts and generated client/server types. Verify the intended compatibility rules and migration order.",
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
        "Compare baseline and current contracts. Check consumer use, API versioning and deprecation or migration plans.",
        "Contract evolution does not establish which consumers use the changed operation."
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
        "Circular dependencies can couple changes and make failure handling harder to reason about.",
        "Follow the witness path. Verify each dependency and whether callbacks or orchestration make the cycle intentional.",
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
        "Check whether services share tables or use isolated schemas and credentials. Verify ownership and migration coordination before changing intentional sharing.",
        "Connection references do not establish shared tables, concurrent writes or corruption.",
    )


def _explain_hublike_dependency(category: str, service: str) -> ReviewExplanation:
    outgoing = category == "outgoing degree"
    return ReviewExplanation(
        f"{service or 'A service'} reaches the configured {'outgoing' if outgoing else 'incoming'} dependency threshold.",
        "Many dependencies can widen the scope of coordinated changes.",
        "Review the listed peers and service responsibilities. A gateway or orchestrator may intentionally have many dependencies.",
        "Dependency degree does not establish traffic, latency or a runtime bottleneck.",
    )


def _explain_message_chains() -> ReviewExplanation:
    return ReviewExplanation(
        "A dependency path reaches the configured service-count threshold.",
        "A chain of dependencies may require coordinated failure handling.",
        "Inspect each edge in the path and whether it participates in the same request. Check boundaries and timeout responsibilities.",
        "A static dependency path is not a request trace; execution order and latency are unknown.",
    )


def _explain_chatty_calls(group: IssueGroup) -> ReviewExplanation:
    consumer, destination = _entity_value(group, "Consumer"), _entity_value(group, "Destination")
    return ReviewExplanation(
        f"{consumer} calls {destination} inside a loop."
        if consumer and destination
        else "An HTTP call appears inside a loop.",
        "The loop may send repeated requests when it executes.",
        "Inspect the loop bounds and call placement. Check whether batching, caching or intentional per-item requests fit the operation.",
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
    title = "Literal address coupling candidate"
    review = (
        "Check the source and all reported alternatives against the selected deployment before "
        "changing an address. An intentional stable service DNS name or external address may be appropriate."
    )
    uncertainty = (
        "A literal address alone does not establish harmful coupling, runtime reachability, "
        "deployed ownership or intent."
    )
    if kinds == {"nginx-routing"}:
        title = "Routing declaration coupling candidate"
        review = (
            "Review this proxy route, its intended upstream and any path/port changes against "
            "the selected deployment. An intentional stable service DNS name may be appropriate."
        )
        uncertainty = "This routing declaration does not establish an application call, runtime reachability or intent."
    elif kinds == {"kubernetes-environment"}:
        title = "Deployment destination coupling candidate"
        review = (
            "Check the selected workload and environment declaration against the intended "
            "deployment. An intentional stable service DNS name may be appropriate."
        )
        uncertainty = "This configuration declaration does not establish an application call, runtime reachability or intent."
    elif kinds == {"initializer_candidate"}:
        title = "Unproven initializer coupling candidate"
        review = (
            "Trace assignments and resolve all reported alternatives before changing a destination. "
            "An intentional stable service DNS name may be appropriate if that value is used."
        )
        uncertainty = "The mutable initializer is unproven as the call destination; runtime use and intent remain unknown."
    return ReviewExplanation(
        title + ": " + (", ".join(destinations) if destinations else group.title),
        "Literal references are candidates for reviewing deployment coupling.",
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
                f"{service or group.identity[1]} is a structural hub candidate.",
                explanation.consequence,
                explanation.review,
                explanation.uncertainty,
            )
        return explanation
    if check == LogicalCheckId.MESSAGE_CHAINS:
        explanation = _explain_message_chains()
        if group.identity[0] == "overview-chain":
            return ReviewExplanation(
                f"{group.identity[1]} starts {len(group.findings)} structural dependency-path candidates.",
                explanation.consequence,
                explanation.review,
                explanation.uncertainty,
            )
        return explanation
    if check == LogicalCheckId.CHATTY_CALLS:
        return _explain_chatty_calls(group)
    guidance: dict[str, tuple[str, str, str]] = {
        LogicalCheckId.SHARED_LIBRARIES: (
            "Shared libraries can couple module changes.",
            "Review the listed artifact and module responsibilities. Shared utility code may be intentional; check versioning and release independence.",
            "Modules may be libraries rather than services; API compatibility is not established.",
        ),
        LogicalCheckId.API_VERSIONING: (
            "Consumers may need an explicit strategy for API evolution.",
            "Check the declared routes against the intended versioning policy, including header, media-type or gateway versioning.",
            "The route heuristic does not establish the complete versioning strategy.",
        ),
        LogicalCheckId.OPENAPI_TOOLING: (
            "Contract generation may rely on tooling outside this module.",
            "Inspect the manifest, inherited dependencies and supplied contracts before adding generation tooling.",
            "External parents and transitive dependencies are not resolved; this does not prove an API contract is missing.",
        ),
        LogicalCheckId.PROTOBUF_DECLARATIONS: (
            "Implicit protobuf declaration settings can make generated interfaces harder to maintain.",
            "Review the reported declaration and intended protobuf syntax, package and Java generation settings.",
            "Declaration hygiene alone does not establish cross-service incompatibility.",
        ),
        LogicalCheckId.JSON_VALIDATION: (
            "Nested validation may not be invoked through the declared parameter annotations.",
            "Check the parameter annotations, actual constraints and any explicit or custom validation before adding cascaded validation.",
            "The annotation heuristic does not establish runtime validation behavior.",
        ),
        LogicalCheckId.CONTROLLER_LAYERING: (
            "Direct persistence access can couple controller and storage responsibilities.",
            "Inspect the controller's repository field and intended layering. Direct access may be deliberate in a small service.",
            "The field heuristic does not prove CRUD-oriented service decomposition.",
        ),
    }
    if check in guidance:
        consequence, review, uncertainty = guidance[check]
        title = group.title
        if check == LogicalCheckId.SHARED_LIBRARIES and _entity_value(group, "Artifact"):
            title = f"Multiple modules depend on the repository-local library {_entity_value(group, 'Artifact')}."
        return ReviewExplanation(title, consequence, review, uncertainty)
    return ReviewExplanation(
        group.title,
        review="Inspect the reported evidence and rule in the application context.",
        uncertainty="Structured context is insufficient for a more specific explanation."
        if not group.entities
        else "",
    )
