"""One captured source inventory supplies all independent analysis pillars."""

import hashlib
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from networkx import DiGraph

from orchestrator.core.analysis.basis import source_limitations
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.probes import infrastructure_endpoint_lines
from orchestrator.core.analysis.proto_declarations import ProtoDeclarations
from orchestrator.core.application import (
    ApplicationModel,
    ContractDocument,
    MavenModule,
    ProtoDeclarationFact,
)
from orchestrator.core.capture import CapturedInputs, _inventory, _read_input, capture
from orchestrator.core.communication.http import RestExtraction, extract_rest, with_java_facts
from orchestrator.core.communication.operation_flow import FlowFacts
from orchestrator.core.communication.python_http import python_http
from orchestrator.core.communication.resilience import extract_resilience
from orchestrator.core.communication.routing import extract_routing
from orchestrator.core.communication.topology import extract_topology
from orchestrator.core.contracts.buf import BufFacts, extract_buf
from orchestrator.core.contracts.generation import (
    GeneratedContract,
    generate_contracts,
    generation_coverage,
    selected_generation_requests,
)
from orchestrator.core.contracts.grpc_sources import bind_grpc_sources
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.contracts.openapi_schema import effective_operation_paths
from orchestrator.core.contracts.protobuf import ProtoBundle, extract_protobuf
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import CONFIG_NAMES, owned_configuration_paths, read_config
from orchestrator.core.discovery.configuration_destinations import (
    configuration_destinations,
    literal_endpoint,
)
from orchestrator.core.discovery.declarations import declaration_facts
from orchestrator.core.discovery.deployment import (
    DeploymentContext,
    ServiceContext,
    context_coverage,
    load_context,
)
from orchestrator.core.discovery.health import extract_health
from orchestrator.core.discovery.inventory import BuildModule, ProjectInventory, project_inventory
from orchestrator.core.discovery.maven import projects
from orchestrator.core.discovery.observability import observability_declarations
from orchestrator.core.discovery.service_size import service_sizes
from orchestrator.core.discovery.services import Service, discover_services, owner
from orchestrator.core.energy.endpoints import energy_endpoints
from orchestrator.core.energy.remote import remote_calls
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.inputs import source_inputs
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaEndpoint,
    JavaFacts,
    JavaHttpDestination,
)
from orchestrator.core.persistence.databases import extract_databases
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import rule_path, source_excerpt
from orchestrator.core.tooling.errors import ScanError, failure_reason
from orchestrator.core.tooling.execution import (
    CURRENT_EXECUTION,
    Execution,
    execution_scope,
    parallel_pair,
    timed,
    verify_timing_location,
)
from orchestrator.core.tooling.semgrep import run_semgrep_many
from orchestrator.core.tooling.toolchain import tool_versions, verify_tools

RULES = ("infra-rules.yml", "persistency-rules.yml")


@timed("pipeline.fingerprint")
def rules_fingerprint() -> str:
    root = Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    files = sorted((root / "orchestrator").rglob("*.py"))
    files.extend(sorted((root / "orchestrator/rules").glob("*.yml")))
    files.extend(sorted((root / "tools/java").rglob("*.java")))
    files.extend(root / name for name in ("pyproject.toml", "uv.lock", "toolchain.lock.json"))
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    for name, version in tool_versions():
        digest.update(name.encode() + b"\0" + version.encode() + b"\0")
    return digest.hexdigest()


@timed("pipeline.deployment")
def _deployment(
    root: Path, cache: ExtractionCache, modules: tuple[BuildModule, ...]
) -> tuple[DeploymentContext | None, tuple[CoverageIssue, ...]]:
    from orchestrator.core.discovery.deployment_selection import (
        DeploymentKind,
        deployment_selections,
    )

    candidates = deployment_selections(root)
    if not candidates:
        return None, ()
    if len(candidates) != 1 or not candidates[0].automatic_context_eligible:
        return None, (
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                ".",
                1,
                "Deployment alternatives or unresolved declarations require one explicit deployment context; source analysis continues.",
            ),
        )
    selected = candidates[0]

    def service_context(
        module: BuildModule, profile: str, environment: tuple[tuple[str, str | None], ...]
    ) -> ServiceContext:
        names = frozenset(
            stem + suffix
            for stem in ("application", f"application-{profile}")
            for suffix in (".properties", ".yml", ".yaml")
        )
        paths = owned_configuration_paths(root / module.root, names | CONFIG_NAMES)
        if any(path.name not in names for path in paths):
            raise ValueError(
                "Automatic deployment selection does not resolve bootstrap configuration"
            )
        files = tuple(path.relative_to(root).as_posix() for path in paths)
        return ServiceContext(
            module.root, module.framework or "unknown", profile, files, environment
        )

    scoped = DeploymentContext(
        root,
        "selected-deployment",
        "",
        selected.inputs,
        (),
        (),
        selected.files if selected.kind is DeploymentKind.COMPOSE else (),
        selected.profiles,
    )
    if selected.kind is DeploymentKind.KUBERNETES:
        from orchestrator.core.discovery.kubernetes_application import application_inputs

        inputs = application_inputs(root, selected, modules)
        by_root = {item.root: item for item in modules}
        kube_selections = tuple(
            service_context(
                by_root[item.root],
                dict(item.environment).get("SPRING_PROFILES_ACTIVE")
                or dict(item.environment).get("QUARKUS_PROFILE")
                or "default",
                item.environment,
            )
            for item in inputs.applications
        )
        return replace(
            scoped, services=kube_selections, aliases=inputs.aliases, routes=inputs.routes
        ), ()
    cache.deployment_context = scoped
    declarations = read_compose(root, cache=cache)
    by_root = {item.root: item for item in modules}
    selections: list[ServiceContext] = []
    for binding in declarations.services:
        module = by_root.get(binding.root or "")
        if module is None or module.framework not in {"spring", "quarkus"}:
            continue
        environment = tuple(binding.environment)
        values = dict(environment)
        profile = values.get(
            "SPRING_PROFILES_ACTIVE" if module.framework == "spring" else "QUARKUS_PROFILE"
        )
        profile = profile or ("default" if module.framework == "spring" else "prod")
        if "," in profile or "$" in profile:
            cache.deployment_context = None
            return None, (
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    1,
                    "Selected deployment profile is unresolved; source analysis continues.",
                ),
            )
        selections.append(service_context(module, profile, environment))
    return replace(scoped, services=tuple(selections)), ()


def _provider_endpoints(cache: ExtractionCache) -> tuple[JavaEndpoint, ...]:
    assert cache.rest is not None
    generated = {item.service: item for item in cache.generated_contracts}
    endpoints = [item for item in cache.rest.endpoints if item.service not in generated]
    for service, contract in generated.items():
        document = contract.decode()
        for operation in contract.operations:
            item = document["paths"][operation.path]
            paths, unknown = effective_operation_paths(
                document, operation.path, item, item[operation.method.lower()]
            )
            witnesses = [
                endpoint
                for endpoint in cache.rest.endpoints
                if (endpoint.service, endpoint.file, endpoint.line)
                == (service, operation.file, operation.line)
            ]
            witness = witnesses[0] if len(witnesses) == 1 else None
            declared_media = (
                witness.declared_media
                if witness and witness.methods and operation.method in witness.methods
                else None
            )
            endpoints.append(
                replace(
                    witness,
                    paths=tuple(sorted(paths)),
                    uncertain=unknown or witness.uncertain,
                    methods=(operation.method,),
                    declared_media=declared_media,
                )
                if witness
                else JavaEndpoint(
                    service,
                    operation.file,
                    operation.line,
                    tuple(sorted(paths)),
                    False,
                    True,
                    (operation.method,),
                )
            )
    return tuple(dict.fromkeys(endpoints))


@timed("pipeline.discovery")
def _source_context(
    root: Path, captured: CapturedInputs, deployment: str | None = None
) -> tuple[ExtractionCache, ProjectInventory, tuple[Service, ...], tuple[CoverageIssue, ...]]:
    cache = ExtractionCache(
        root,
        execution=CURRENT_EXECUTION.get() or Execution(),
        configurations={},
        captured_hashes=captured.file_hashes,
    )
    inventory = project_inventory(root, cache=cache)
    deployment_coverage: tuple[CoverageIssue, ...]
    if deployment is not None:
        cache.deployment_context = load_context(root, root / deployment)
        deployment_coverage = ()
    else:
        try:
            cache.deployment_context, deployment_coverage = _deployment(
                root, cache, inventory.modules
            )
        except ValueError:
            cache.deployment_context = None
            deployment_coverage = (
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    1,
                    "Optional deployment declarations are malformed or unresolved; source analysis continues.",
                ),
            )
    services = discover_services(root, cache=cache)
    for path, project in projects(root, cache=cache):
        if not project.artifact_id or not project.packaging:
            file = path.relative_to(root).as_posix()
            cache.discovery_coverage[file] = CoverageIssue(
                CoverageReason.UNSUPPORTED, file, 1, "Maven artifactId or packaging is empty."
            )
    cache.java_services = services
    cache.java_inputs = source_inputs(
        root, services, inventory=inventory, file_hashes=captured.file_hashes
    )
    return cache, inventory, services, deployment_coverage


async def _provider_contracts(
    root: Path,
    services: tuple[Service, ...],
    cache: ExtractionCache,
    inventory: ProjectInventory,
    configuration: dict[str, dict[str, str]],
) -> tuple[tuple[ContractDocument, ...], tuple[CoverageIssue, ...], str | None]:
    repository = OpenApiSpecRepository(cache=cache)
    specs = repository.load(root)
    generation_input, requests, selection_coverage = selected_generation_requests(
        root, services, cache, inventory=inventory, configuration=configuration
    )
    provider_failure = None
    unavailable: tuple[CoverageIssue, ...] = ()
    try:
        cache.generated_contracts, unavailable = await generate_contracts(
            root, services, cache=cache, manifest=generation_input, requests=requests
        )
    except Exception as exc:
        provider_failure = failure_reason("Provider extraction", exc)
    # Acquisition owns these obligations for both captures; selection only forwards them.
    contract_coverage = (
        *repository.coverage,
        *(generation_coverage(item) for item in cache.generated_contracts),
        *selection_coverage,
        *unavailable,
    )
    return (
        tuple(
            ContractDocument.from_schema(name, document, repository.paths.get(name, ()))
            for name, document in sorted(specs.items())
        ),
        tuple(contract_coverage),
        provider_failure,
    )


async def _buf_facts(root: Path, services: tuple[Service, ...]) -> tuple[BufFacts, str | None]:
    buf_failure = None
    try:
        buf = await extract_buf(root, services)
    except Exception as exc:
        buf_failure = failure_reason("Protobuf extraction", exc)
        buf = BufFacts(coverage=(CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, buf_failure),))
    return buf, buf_failure


@dataclass(frozen=True, slots=True)
class _BaselineFacts:
    contracts: tuple[ContractDocument, ...] = ()
    generated_contracts: tuple[GeneratedContract, ...] = ()
    contract_coverage: tuple[CoverageIssue, ...] = ()
    buf: BufFacts = BufFacts()
    ingestion_failures: tuple[str, ...] = ()
    buf_failure: str | None = None
    flow: FlowFacts | None = None
    discovery_coverage: tuple[CoverageIssue, ...] = ()


async def _extract_baseline(
    root: Path, captured: CapturedInputs, deployment: str | None = None
) -> _BaselineFacts:
    try:
        if deployment is not None and deployment not in captured.text:
            raise ScanError("Selected deployment context is unavailable in the baseline.")
        cache, inventory, services, _ = _source_context(root, captured, deployment)
        with execution_scope(cache.execution):
            with timed("pipeline.java"):
                java = await extract_java(root, services, cache=cache)
            with timed("pipeline.rest"):
                cache.rest = with_java_facts(extract_rest(root, services, java, cache=cache), java)
            with timed("pipeline.configuration"):
                configuration = {
                    item.root: read_config(root / item.root, cache=cache) for item in services
                }
            with timed("pipeline.providers"):
                contracts, coverage, provider_failure = await _provider_contracts(
                    root, services, cache, inventory, configuration
                )
            with timed("pipeline.protobuf"):
                buf, buf_failure = await _buf_facts(root, services)
        facts = _BaselineFacts(
            contracts,
            cache.generated_contracts,
            coverage,
            buf,
            tuple(f for f in (provider_failure, buf_failure) if f),
            buf_failure,
            FlowFacts(
                services,
                java,
                cache.rest,
                energy_endpoints(
                    services, java, _provider_endpoints(cache), contracts, configuration
                ),
                remote=remote_calls(services, java, configuration, captured.text),
            ),
            tuple(cache.discovery_coverage.values()),
        )
    except Exception as exc:
        failure = failure_reason("Extraction", exc)
        facts = _BaselineFacts(ingestion_failures=(failure,), buf_failure=failure)
    return replace(
        facts,
        contract_coverage=(*facts.contract_coverage, *captured.coverage, *captured.excluded),
        ingestion_failures=(
            *facts.ingestion_failures,
            *(f"{issue.file}: {issue.detail}" for issue in captured.coverage),
        ),
    )


async def _extract_facts(
    root: Path, captured: CapturedInputs, deployment: str | None = None
) -> ApplicationModel:
    cache, inventory, services, deployment_coverage = _source_context(root, captured, deployment)
    if cache.deployment_context is not None:
        from orchestrator.core.discovery.deployment_relationships import contextual_relationships
        from orchestrator.core.discovery.gateway import gateway_inventory

        routes = gateway_inventory(root, services, cache.deployment_context, cache=cache)
        relationships = contextual_relationships(
            root, services, cache.deployment_context, cache=cache
        )
        cache.deployment_context = replace(
            cache.deployment_context,
            routes=(*cache.deployment_context.routes, *routes.routes),
            relationships=(*relationships, *routes.relationships),
        )
    assert cache.java_inputs is not None
    source_files = captured.text
    proto_files = {name: text for name, text in source_files.items() if name.endswith(".proto")}

    async def scan_rules() -> None:
        with timed("pipeline.semgrep"):
            await run_semgrep_many(root, tuple(rule_path(rule) for rule in RULES), cache=cache)

    async def java_facts() -> JavaFacts:
        with timed("pipeline.java"):
            return await extract_java(root, services, cache=cache)

    with execution_scope(cache.execution):
        _, java = await parallel_pair(scan_rules, java_facts)
        with timed("pipeline.rest"):
            cache.rest = with_java_facts(extract_rest(root, services, java, cache=cache), java)
            cache.rest = replace(
                cache.rest, coverage=(*cache.rest.coverage, *source_limitations(root, cache=cache))
            )
        with timed("pipeline.configuration"):
            configuration = {
                item.root: read_config(root / item.root, cache=cache) for item in services
            }
            routing = extract_routing(root, source_files, services, configuration, cache=cache)
        with timed("pipeline.resilience"):
            resilience = extract_resilience(
                root, services, java, cache.rest, cache=cache, proto_files=proto_files
            )
        rest = cache.rest

        async def providers() -> tuple[
            tuple[ContractDocument, ...], tuple[CoverageIssue, ...], str | None
        ]:
            with timed("pipeline.providers"):
                return await _provider_contracts(root, services, cache, inventory, configuration)

        async def topology() -> DiGraph:
            with timed("pipeline.topology"):
                return await extract_topology(root, services, rest, java, cache=cache)

        (contracts, contract_coverage, provider_failure), graph = await parallel_pair(
            providers, topology
        )
        failures = [provider_failure] if provider_failure else []
        if cache.topology_failure:
            failures.append(cache.topology_failure)
        with timed("pipeline.databases"):
            databases = await extract_databases(root, services, cache=cache)
        with timed("pipeline.protobuf"):
            protobuf = extract_protobuf(root, services, source_files=proto_files)
            buf, buf_failure = await _buf_facts(root, services)
            if not buf_failure:
                buf = bind_grpc_sources(
                    root, services, buf, java, configuration, source_files, cache=cache
                )
        if buf_failure:
            failures.append(buf_failure)
    declarations = []
    for file, content in proto_files.items():
        if any(part.startswith(".") or part in {"tests", "test"} for part in Path(file).parts):
            continue
        parsed = ProtoDeclarations.parse(content)
        service = next((item for item in services if item.name == owner(file, services)), None)
        prefix = service.root.rstrip("/") + "/" if service and service.root != "." else ""
        java_service = prefix + "pom.xml" in source_files or any(
            name.startswith(prefix + "src/main/java/") for name in source_files
        )
        declarations.append(
            ProtoDeclarationFact(
                file, parsed.has_syntax, parsed.has_package, parsed.has_java_package, java_service
            )
        )
    hardcoded = []
    findings = cache.scans["infra-rules.yml"].findings
    probe_lines = {
        relative: infrastructure_endpoint_lines(relative, source_files.get(relative, ""))
        for relative in dict.fromkeys(f.path.relative_to(root).as_posix() for f in findings)
    }
    for finding in findings:
        relative = finding.path.relative_to(root).as_posix()
        # Java endpoint evidence must come from a qualified outbound HTTP site.
        if relative.endswith(".java") or finding.line in probe_lines[relative]:
            continue
        violation = finding.to_violation(relative_to=root)
        hardcoded.append(
            replace(
                violation,
                presentation=FindingPresentation(
                    identity=(
                        str(violation.rule_id or "infra.hardcoded_endpoints"),
                        hashlib.sha256(violation.line_content.strip().encode()).hexdigest(),
                    ),
                    sources=violation.presentation.sources if violation.presentation else (),
                    title=violation.issue,
                    category=violation.rule_id or "infra.hardcoded_endpoints",
                    entities=(ReportEntity("Source", f"{relative}:{finding.line}"),),
                ),
            )
        )
    destinations = set()
    for call in java.http_calls:
        if call.receiver not in {HttpReceiverKind.SUPPORTED, HttpReceiverKind.WEBCLIENT}:
            continue
        for evidence in (
            call.destinations
            or (JavaHttpDestination(call.destination, "proven", False, call.line),)
            if call.destination
            else call.destinations
        ):
            value = evidence.value
            # Only a complete literal authority is evidence; a dynamic path may remain unknown.
            if not re.match(r"^https?://[A-Za-z0-9_.-]+:[0-9]+(?:[/?#]|$)", value):
                continue
            try:
                endpoint_url = urlsplit(value)
                port = endpoint_url.port
            except ValueError:
                continue
            if port is None:
                continue
            destination = f"{endpoint_url.scheme}://{endpoint_url.hostname}:{port}"
            identity = (call.file, str(call.line), str(call.column), destination, evidence.kind)
            if identity in destinations:
                continue
            destinations.add(identity)
            content = source_files[call.file].splitlines()[call.line - 1].strip()
            issue = (
                f"Initializer destination coupling candidate: outbound HTTP call may use {destination}; mutable field value is unproven."
                if evidence.kind == "initializer_candidate"
                else f"Hardcoded destination coupling: outbound HTTP call uses {destination}."
            )
            hardcoded.append(
                Violation(
                    severity=Severity.WARNING,
                    file=call.file,
                    line_number=call.line,
                    line_content=content,
                    issue=issue,
                    rule_id=RuleId.HARDCODED_ENDPOINT,
                    presentation=FindingPresentation(
                        identity=identity,
                        title=issue,
                        category=RuleId.HARDCODED_ENDPOINT,
                        entities=(ReportEntity("Destination", destination),),
                        sources=(
                            *source_excerpt(source_files, call.file, call.line),
                            *(
                                source_excerpt(
                                    source_files,
                                    call.file,
                                    evidence.line,
                                    "mutable initializer candidate",
                                )
                                if evidence.kind == "initializer_candidate"
                                and evidence.line != call.line
                                else ()
                            ),
                        ),
                    ),
                )
            )
    configuration_evidence = configuration_destinations(source_files, services)
    python_evidence = python_http(source_files, services)
    endpoint_evidence = (*configuration_evidence.destinations, *python_evidence.destinations)
    semantic_sites = {(d.file, d.line) for d in endpoint_evidence}
    hardcoded = [v for v in hardcoded if (str(v.file), v.line_number) not in semantic_sites]
    for endpoint in endpoint_evidence:
        endpoint_destination = literal_endpoint(endpoint.value)
        assert endpoint_destination is not None
        identity = (
            endpoint.file,
            str(endpoint.line),
            str(endpoint.column),
            endpoint_destination,
            endpoint.kind,
        )
        if identity in destinations:
            continue
        destinations.add(identity)
        detail = (
            "urllib request destination; Python provider/payload contracts remain unsupported"
            if endpoint.kind == "python-urllib-call"
            else "routing/configuration evidence does not establish an application call"
        )
        issue = f"Hardcoded destination coupling: {endpoint.kind} uses {endpoint_destination}; {detail}."
        hardcoded.append(
            Violation(
                severity=Severity.WARNING,
                file=endpoint.file,
                line_number=endpoint.line,
                line_content=source_files[endpoint.file].splitlines()[endpoint.line - 1].strip(),
                issue=issue,
                rule_id=RuleId.HARDCODED_ENDPOINT,
                presentation=FindingPresentation(
                    identity=identity,
                    title=issue,
                    category=RuleId.HARDCODED_ENDPOINT,
                    entities=(ReportEntity("Destination", endpoint_destination),),
                    sources=source_excerpt(
                        source_files, endpoint.file, endpoint.line, endpoint.source or ""
                    ),
                ),
            )
        )
    modules = tuple(
        MavenModule(
            path.relative_to(root).as_posix(),
            project.group_id,
            project.artifact_id,
            project.packaging,
            project.dependencies,
            project.plugins,
        )
        for path, project in projects(root, cache=cache)
    )
    coverage = (
        *graph.graph.get("coverage", ()),
        *deployment_coverage,
        *cache.discovery_coverage.values(),
        *(context_coverage(cache.deployment_context) if cache.deployment_context else ()),
    )
    return ApplicationModel(
        services,
        tuple(graph.graph.get("calls", ())),
        contracts,
        modules,
        cache.rest,
        protobuf,
        buf=buf,
        coverage=tuple(coverage),
        contract_coverage=tuple(contract_coverage),
        generated_contracts=cache.generated_contracts,
        java_inputs=cache.java_inputs,
        architecture=cache.architecture,
        source_files=source_files,
        source_hashes=captured.file_hashes,
        configuration=configuration,
        databases=databases,
        hardcoded_endpoints=tuple(hardcoded),
        routing=routing,
        resilience=resilience,
        health=extract_health(root, services, cache),
        service_sizes=service_sizes(services, inventory.modules, java, cache.java_inputs),
        observability=observability_declarations(
            root, source_files, services, inventory.modules, configuration, cache
        ),
        declarations=declaration_facts(
            source_files, services, configuration, cache.deployment_context
        ),
        endpoint_coverage=(*configuration_evidence.coverage, *python_evidence.coverage),
        provider_endpoints=_provider_endpoints(cache),
        java=java,
        proto_declarations=tuple(declarations),
        deployment=replace(cache.deployment_context, target=Path("."))
        if cache.deployment_context
        else None,
        provider_failure=provider_failure,
        ingestion_failures=tuple(failures),
        buf_failure=buf_failure,
        topology_failure=cache.topology_failure,
        application_inventory=inventory.modules,
        source_fingerprint=captured.fingerprint,
        source_revision=captured.revision,
        target_name=captured.name,
        rule_fingerprint=rules_fingerprint(),
        tool_versions=dict(tool_versions()),
    )


async def _extract(
    root: Path, captured: CapturedInputs, deployment: str | None = None
) -> ApplicationModel:
    try:
        model = await _extract_facts(root, captured, deployment)
    except Exception as exc:
        failure = failure_reason("Extraction", exc)
        model = ApplicationModel(
            services=(),
            calls=(),
            contracts=(),
            modules=(),
            rest=RestExtraction(()),
            protobuf=ProtoBundle((), (), False),
            source_files=captured.text,
            source_hashes=captured.file_hashes,
            source_fingerprint=captured.fingerprint,
            source_revision=captured.revision,
            target_name=captured.name,
            rule_fingerprint=rules_fingerprint(),
            tool_versions=dict(tool_versions()),
            provider_failure=failure,
            topology_failure=failure,
            buf_failure=failure,
            extraction_failure=failure,
            ingestion_failures=(failure,),
        )
    return replace(
        model,
        coverage=(*model.coverage, *captured.coverage, *captured.excluded),
        ingestion_failures=(
            *model.ingestion_failures,
            *(f"{issue.file}: {issue.detail}" for issue in captured.coverage),
        ),
    )


@timed("pipeline.verify_capture")
def _verify_capture(root: Path, captured: CapturedInputs) -> None:
    if root.resolve() != root or not root.is_dir():
        raise ValueError("Captured source changed during extraction")
    before = _inventory(root)
    if (
        before.keys() != captured.file_hashes.keys()
        or any(
            hashlib.sha256(_read_input(root / name, before[name][2])).hexdigest() != expected
            for name, expected in captured.file_hashes.items()
        )
        or _inventory(root) != before
    ):
        raise ValueError("Captured source changed during extraction")


async def build_application_model(
    target: Path, baseline: Path | None = None, *, deployment_context: Path | None = None
) -> ApplicationModel:
    target = target.resolve()
    verify_timing_location(target)
    if baseline is not None:
        baseline = baseline.resolve()
        if target.is_relative_to(baseline) or baseline.is_relative_to(target):
            raise ScanError("Target and baseline directories must not overlap.")
        verify_timing_location(baseline)
    selected = None
    if deployment_context is not None:
        path = (target / deployment_context).resolve()
        if not path.is_relative_to(target):
            raise ValueError("Deployment context must belong to the captured target")
        selected = path.relative_to(target).as_posix()
    with (
        execution_scope() as execution,
        tempfile.TemporaryDirectory(prefix="maze-captured-") as temporary,
    ):
        with timed("pipeline.capture"):
            current = capture(target)
            previous = capture(baseline) if baseline is not None else None
        root = Path(temporary).resolve() / "candidate"
        root.mkdir()
        with timed("pipeline.materialize"):
            current.materialize(root)
        if selected is not None:
            load_context(root, root / selected)
        with timed("pipeline.extract"):
            model = await _extract(root, current, selected)
        if previous is not None:
            old_root = Path(temporary).resolve() / "baseline"
            old_root.mkdir()
            with timed("pipeline.materialize"):
                previous.materialize(old_root)
            with timed("pipeline.baseline"):
                old = await _extract_baseline(old_root, previous, selected)
            model = replace(
                model,
                baseline_present=True,
                baseline_fingerprint=previous.fingerprint,
                baseline_revision=previous.revision,
                baseline_contracts=old.contracts,
                baseline_generated_contracts=old.generated_contracts,
                baseline_contract_coverage=old.contract_coverage,
                baseline_flow=old.flow,
                coverage=(
                    *model.coverage,
                    *(replace(i, detail="Baseline: " + i.detail) for i in old.discovery_coverage),
                ),
                buf=replace(
                    model.buf,
                    baseline_images=old.buf.images,
                    coverage=(*model.buf.coverage, *old.buf.coverage),
                ),
                buf_failure=model.buf_failure or old.buf_failure,
                ingestion_failures=(
                    *model.ingestion_failures,
                    *("Baseline: " + error for error in old.ingestion_failures),
                ),
            )
            _verify_capture(old_root, previous)
        _verify_capture(root, current)
        with timed("pipeline.verify_tools"):
            verify_tools(execution)
    return model
