"""Bounded Java REST call extraction; unsupported expressions remain coverage gaps."""

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.capabilities import ExtractionCapability, extraction_capabilities
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import DestinationKind, current_context
from orchestrator.core.discovery.property_resolution import configuration_barrier
from orchestrator.core.discovery.resolution import ServiceResolver, expand, service_alias_key
from orchestrator.core.discovery.services import (
    Service,
    discover_services,
    ignored,
    owner,
    service_aliases,
)
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaClient,
    JavaController,
    JavaDto,
    JavaEndpoint,
    JavaFacts,
    JavaHttpCall,
    JavaLoopCall,
    JavaPayload,
    JavaRequest,
    JavaResponse,
    JavaResponseKind,
)
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.source import source_excerpt, source_identity


@dataclass(frozen=True, slots=True)
class RestOperation:
    source: str
    destination: str | None
    file: str
    line: int
    method: str
    path: str | None
    query_parameters: tuple[str, ...] = ()
    header_parameters: tuple[str, ...] = ()
    query_known: bool = True
    headers_known: bool = False
    response_type: str | None = None
    request_body_known: bool = False
    response_kind: JavaResponseKind = JavaResponseKind.DECLARATION
    call_name: str | None = None
    request_type: str | None = None
    request_present: bool | None = None
    request_media: tuple[str, ...] | None = None
    column: int = 0
    contract_owner: str | None = None
    contract_path: str | None = None
    contract_detail: str | None = None
    contract_coverage_reason: CoverageReason | None = None
    routing_sources: tuple[SourceExcerpt, ...] = ()
    receiver: HttpReceiverKind = HttpReceiverKind.UNKNOWN
    response_media: tuple[str, ...] | None = None
    path_uncertain: bool = False
    method_only: bool = False


@dataclass(frozen=True, slots=True)
class HttpClientBinding:
    source: str
    destination: str | None
    file: str
    line: int
    check_id: str = "annotated-http-client"
    column: int = 0
    destination_kind: DestinationKind = DestinationKind.UNKNOWN
    resolution_detail: str = ""
    receiver: HttpReceiverKind = HttpReceiverKind.UNKNOWN


@dataclass(frozen=True, slots=True)
class HttpDestinationWitness:
    """Source-qualified destination evidence without a complete consumer contract."""

    source: str
    destination: str
    file: str
    line: int
    column: int
    name: str
    argument_sha256: str


@dataclass(frozen=True, slots=True)
class RestExtraction:
    operations: tuple[RestOperation, ...]
    coverage: tuple[CoverageIssue, ...] = ()
    dtos: tuple[JavaDto, ...] = ()
    clients: tuple[HttpClientBinding, ...] = ()
    controllers: tuple[JavaController, ...] = ()
    endpoints: tuple[JavaEndpoint, ...] = ()
    loops: tuple[JavaLoopCall, ...] = ()
    payloads: tuple[JavaPayload, ...] = ()
    capabilities: tuple[ExtractionCapability, ...] = ()
    destination_witnesses: tuple[HttpDestinationWitness, ...] = ()


_QUOTED = re.compile(
    r'"""(?:\\[\s\S]|(?!""")[^\\])*"""'
    r'|"(?:\\[\s\S]|[^"\\])*"'
    r"|'(?:\\[\s\S]|[^'\\])*'"
)
_COMMENTS = re.compile(_QUOTED.pattern + r"|/\*[\s\S]*?\*/|//[^\n]*")
_REST = re.compile(
    r"\.(?P<call>getForObject|getForEntity|postForObject|postForEntity|put|delete|headForHeaders|optionsForAllow)\s*\(",
)
_ARGUMENT_TOKENS = re.compile(_QUOTED.pattern + r"|[(){}\[\],;]")
_ANNOTATION = r"@(?:[\w$]+\.)*"
_CLIENT = re.compile(
    _ANNOTATION + r"(?P<kind>FeignClient|RegisterRestClient)\b\s*(?:\((?P<args>[^)]*)\))?"
)
_LITERAL = re.compile(r'"([^"\\]*)"')
_CLIENT_TYPES = {
    "FeignClient": "org.springframework.cloud.openfeign.FeignClient",
    "RegisterRestClient": "org.eclipse.microprofile.rest.client.inject.RegisterRestClient",
}


def literal_destination(argument: str) -> str | None:
    """Only unescaped string-literal concatenation qualifies independent topology."""
    if not re.fullmatch(r'"[^"\\\r\n]*"(?:\s*\+\s*"[^"\\\r\n]*")*', argument):
        return None
    return "".join(re.findall(r'"([^"\\]*)"', argument))


def _uncomment(text: str) -> str:
    return _COMMENTS.sub(
        lambda m: m[0] if m[0].startswith(('"', "'")) else re.sub(r"[^\n]", " ", m[0]), text
    )


def _arguments(text: str, start: int) -> tuple[str, ...] | None:
    """Split a recognized call's arguments, preserving nested expressions and lines."""
    stack = [")"]
    arguments: list[str] = []
    first = start
    for token in _ARGUMENT_TOKENS.finditer(text, start):
        value = token[0]
        if value in {"(", "{", "["}:
            stack.append({"(": ")", "{": "}", "[": "]"}[value])
        elif value in {")", "}", "]"}:
            if value != stack.pop():
                return None
            if not stack:
                return (*arguments, text[first : token.start()].strip())
        elif value == "," and len(stack) == 1:
            arguments.append(text[first : token.start()].strip())
            first = token.end()
        elif value == ";":
            return None
    return None


def _mapping_queries(arguments: str, config: dict[str, str]) -> tuple[tuple[str, ...], bool]:
    """Extract literal Spring mapping params; unresolved expressions stay unknown."""
    attributes = _arguments("(" + arguments + ")", 1)
    if attributes is None:
        return (), False
    names: list[str] = []
    known = True
    for attribute in attributes:
        assignment = re.fullmatch(r"params\s*=\s*([\s\S]*)", attribute)
        if assignment is None:
            continue
        expression = assignment[1].strip()
        values = (
            _arguments("(" + expression[1:-1] + ")", 1)
            if expression.startswith("{") and expression.endswith("}")
            else (expression,)
        )
        if values is None:
            known = False
            continue
        for value in values:
            if not value and expression == "{}":
                continue
            literal = _LITERAL.fullmatch(value)
            if literal is None:
                known = False
                continue
            condition = literal[1]
            name, separator, _ = condition.partition("=")
            # SpringMvcContract ignores negated conditions. A bare presence
            # condition supplies no fixed value, so it cannot prove supply.
            if (not separator and name.startswith("!")) or (separator and name.endswith("!")):
                continue
            if not separator:
                known = False
                continue
            for _ in range(10):
                expanded = expand(config, name)
                if expanded == name:
                    break
                name = expanded
            if not name or "${" in name or "#{" in name:
                known = False
            else:
                names.append(name)
    return tuple(dict.fromkeys(names)), known


def _named_attribute(arguments: str, name: str) -> str | None:
    attributes = _arguments("(" + arguments + ")", 1)
    if attributes is None:
        return ""  # Malformed attributes cannot establish an absent prefix.
    for attribute in attributes:
        assignment = re.fullmatch(re.escape(name) + r"\s*=\s*([\s\S]*)", attribute)
        if assignment:
            return assignment[1].strip()
    return None


def _literal_path(arguments: str) -> str | None:
    """Distinguish omitted paths from explicit expressions outside literal coverage."""
    expression = _named_attribute(arguments, "path")
    if expression is None:
        expression = _named_attribute(arguments, "value")
    if expression is None:
        attributes = _arguments("(" + arguments + ")", 1)
        if attributes is None:
            return None
        positional = [
            attribute
            for attribute in attributes
            if attribute and not re.match(r"\w+\s*=", attribute)
        ]
        if not positional:
            return ""
        if len(positional) != 1:
            return None
        expression = positional[0]
    literal = _LITERAL.fullmatch(expression)
    return literal[1] if literal else None


def _client_url(
    arguments: str, kind: str, config: dict[str, str], default_key: str = ""
) -> tuple[str, bool]:
    if configuration_barrier(config):
        return "", True
    target_expression = next(
        (
            expression
            for name in ("name", "value", "configKey")
            if (expression := _named_attribute(arguments, name)) is not None
        ),
        arguments.strip(),
    )
    target_literal = _LITERAL.fullmatch(target_expression)
    target = target_literal[1] if target_literal else default_key
    expression = _named_attribute(arguments, "baseUri" if kind == "RegisterRestClient" else "url")
    literal = _LITERAL.fullmatch(expression) if expression is not None else None
    unresolved = expression is not None and literal is None
    value = literal[1] if literal and literal[1] else "" if unresolved else target
    if kind == "FeignClient" and expression is None:
        configured = {
            config[key]
            for key in (
                f"spring.cloud.openfeign.client.config.{target}.url",
                f"feign.client.config.{target}.url",
            )
            if key in config
        }
        if len(configured) > 1:
            return "", True
        if configured:
            value = configured.pop()
        elif "maze.unknown-configuration-source" in config:
            return "", True
    if kind == "RegisterRestClient" and target:
        overrides = {
            config[key]
            for suffix in ("url", "uri")
            for key in (
                f"quarkus.rest-client.{target}.{suffix}",
                f'quarkus.rest-client."{target}".{suffix}',
                f"{target}/mp-rest/{suffix}",
            )
            if key in config
        }
        if len(overrides) > 1:
            return "", True
        if overrides:
            value = overrides.pop()
            unresolved = False
        elif (
            "maze.unknown-configuration-source" in config
            or expression is None
            and "maze.selected-context" in config
        ):
            return "", True
    for _ in range(10):
        expanded = expand(config, value)
        if expanded == value:
            break
        value = expanded
    return value, unresolved or "${" in value or "#{" in value


def _stork_destination(source: str, value: str, resolver: ServiceResolver) -> str | None:
    """Resolve static Stork instances only through exact, source-owned aliases."""
    config = resolver.configs[source]
    if configuration_barrier(config) or "maze.unknown-configuration-source" in config:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if (
        parsed.scheme != "stork"
        or not re.fullmatch(r"[A-Za-z0-9_-]+", parsed.netloc)
        or parsed.query
        or parsed.fragment
    ):
        return None
    prefix = f"quarkus.stork.{parsed.netloc}.service-discovery."
    if expand(config, config.get(prefix + "type", "")) != "static":
        return None
    addresses = expand(config, config.get(prefix + "address-list", ""))
    destinations = set()
    for address in addresses.split(","):
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*):([0-9]{1,5})", address.strip())
        if match is None:
            return None
        host, port = match.groups()
        if (
            not 1 <= int(port) <= 65535
            or host.lower().rstrip(".") == "localhost"
            or host.startswith("127.")
        ):
            return None
        destination = resolver.resolve(source, "http://" + address.strip())
        if destination is None or resolver.aliases.get(service_alias_key(host)) != {destination}:
            return None
        destinations.add(destination)
    return next(iter(destinations)) if len(destinations) == 1 else None


def _route_uri(value: str | None) -> tuple[str | None, tuple[str, ...], bool]:
    if value is None:
        return None, (), True
    parsed = urlsplit(value)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    names = tuple(name for name, value in pairs if not re.search(r"[{}]", name + value))
    return (
        None if parsed.scheme or parsed.netloc else parsed.path,
        names,
        not bool(re.search(r"[{}]", parsed.query)),
    )


def _bind_contract(call: RestOperation, resolver: ServiceResolver, value: str) -> RestOperation:
    """Keep deployed destinations separate from reviewed contract ownership."""
    cache = resolver.cache
    context = current_context(cache.target, cache=cache) if cache else None
    if (
        context is None
        or "maze.selected-context" not in resolver.configs[call.source]
        or configuration_barrier(resolver.configs[call.source])
        or any(token in value for token in ("${", "#{"))
        or value.lower().startswith("stork:")
    ):
        return call
    parsed = urlsplit(value if "://" in value else "http://" + value)
    routes = resolver.matching_routes(
        call.source, parsed._replace(path=call.path or parsed.path, query="", fragment="").geturl()
    )
    if not routes:
        if any(urlsplit(r.prefix).hostname == parsed.hostname for r in context.routes):
            return replace(
                call,
                contract_detail="No reviewed gateway route matches the request path.",
                contract_coverage_reason=CoverageReason.DYNAMIC_DESTINATION,
            )
        return call
    choices = {(r.destination, r.contract_service, r.contract_file, r.rewrites) for r in routes}
    if len(choices) != 1:
        return replace(
            call,
            contract_detail="Matching gateway routes disagree on destination, contract or rewrites.",
            contract_coverage_reason=CoverageReason.AMBIGUOUS_SERVICE,
        )
    route = routes[0]
    if call.path is None:
        return replace(
            call,
            contract_detail="Gateway request path is unresolved.",
            contract_coverage_reason=CoverageReason.UNKNOWN_SCHEMA,
        )
    path, reason = route.forward_path(call.path)
    if reason:
        return replace(
            call, contract_detail=reason, contract_coverage_reason=CoverageReason.UNSUPPORTED
        )
    contract_owner: str | None
    if route.contract_file is not None:
        contract_owner = "external:" + route.contract_file
    else:
        root = route.contract_service or route.destination
        owners = {s.name for s in cache.java_services if s.root == root} if cache else set()
        contract_owner = next(iter(owners)) if len(owners) == 1 else None
    if contract_owner is None:
        return replace(
            call,
            contract_path=path,
            contract_detail="External destination has no reviewed provider contract binding.",
            contract_coverage_reason=CoverageReason.MISSING_CONTRACT,
        )
    return replace(
        call,
        contract_owner=contract_owner,
        contract_path=path,
        contract_detail="Provider contract and ordered path rewrites are explicitly selected in "
        + context.manifest
        + "; remote deployment identity is not independently verified.",
    )


def _ast_client(
    client: JavaClient,
    source: str,
    resolver: ServiceResolver,
    default_key: str = "",
    *,
    target: Path,
) -> tuple[tuple[RestOperation, ...], tuple[HttpClientBinding, ...], tuple[CoverageIssue, ...]]:
    """Interpret bounded HTTP annotations on AST-owned declarations."""
    candidates = [a for a in client.annotations if a.name in _CLIENT_TYPES]
    if len(candidates) != 1 or candidates[0].qualified_name != _CLIENT_TYPES[candidates[0].name]:
        return (
            (),
            (),
            (
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    client.file,
                    client.line,
                    "Client annotation is not uniquely qualified as a supported framework annotation; no REST binding or topology edge is established.",
                ),
            ),
        )
    annotations = {a.name: a.arguments for a in client.annotations}
    kind = "FeignClient" if "FeignClient" in annotations else "RegisterRestClient"
    arguments = annotations[kind]
    config = resolver.configs[source]
    value, unresolved_url = _client_url(arguments, kind, config, default_key)
    stork = value.lower().startswith("stork:")
    if stork:
        destination = _stork_destination(source, value, resolver)
        unresolved_url = unresolved_url or destination is None
        status = DestinationKind.INTERNAL if destination is not None else DestinationKind.UNKNOWN
        detail = (
            "Stork static address-list resolves every configured instance to the same source-owned application; invocation reachability is unknown."
            if destination is not None
            else "Stork discovery has no complete static address-list with one exact source-owned application; destination remains unknown."
        )
    else:
        destination = resolver.resolve(source, value) if value else None
        status = resolver.destination_kind(source, value, destination)
        detail = _resolution_detail(config, value, status)
    bindings = (
        HttpClientBinding(
            source,
            destination,
            client.file,
            client.line,
            destination_kind=status,
            resolution_detail=detail,
        ),
    )
    coverage = []
    if unresolved_url:
        coverage.append(
            CoverageIssue(
                CoverageReason.DYNAMIC_DESTINATION,
                client.file,
                client.line,
                detail
                if stork
                else "Client URL is not a complete literal or configured URL is unresolved/ambiguous; destination and base path remain unresolved.",
            )
        )
    class_path = (
        _literal_path(annotations["RequestMapping"])
        if "RequestMapping" in annotations
        else _literal_path(annotations["Path"])
        if "Path" in annotations
        else ""
    )
    feign_path = _named_attribute(arguments, "path")
    if feign_path is not None:
        prefix = _LITERAL.fullmatch(feign_path)
        class_path = prefix[1] if prefix and class_path is not None else None
    if unresolved_url:
        class_path = None
    if "://" in value and class_path is not None:
        class_path = "/".join(
            p for p in (urlsplit(value).path.strip("/"), class_path.strip("/")) if p
        )
    elif "${" in value:
        class_path = None
    class_path, class_query, class_query_known = _route_uri(class_path)
    operations = []
    for method in client.methods:
        mappings = {a.name: a.arguments for a in method.annotations}
        spring = next(
            (
                name
                for name in (
                    "GetMapping",
                    "PostMapping",
                    "PutMapping",
                    "DeleteMapping",
                    "PatchMapping",
                )
                if name in mappings
            ),
            None,
        )
        jax = next(
            (
                name
                for name in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
                if name in mappings
            ),
            None,
        )
        mapping_query: tuple[str, ...] = ()
        mapping_query_known = True
        if spring is not None:
            http_method = spring.removesuffix("Mapping").upper()
            method_path = _literal_path(mappings[spring])
            mapping_query, mapping_query_known = _mapping_queries(mappings[spring], config)
        elif jax is not None:
            http_method = jax
            method_path = _literal_path(mappings["Path"]) if "Path" in mappings else ""
        else:
            # Normalization records an uncovered method with its full identity.
            continue
        method_path, method_query, method_query_known = _route_uri(method_path)
        path = (
            "/" + "/".join(p.strip("/") for p in (class_path, method_path) if p and p.strip("/"))
            if class_path is not None and method_path is not None
            else None
        )
        if path and "${" in path:
            path = None
        if path is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    method.file,
                    method.first,
                    "Client class-level or method path is unresolved or outside supported literal mappings.",
                )
            )
        params = method.parameters
        query = re.findall(
            _ANNOTATION + r'(?:RequestParam|QueryParam)\s*\(\s*(?:(?:value|name)\s*=\s*)?"([^"]+)"',
            params,
        )
        query_known = (
            mapping_query_known
            and class_query_known
            and method_query_known
            and len(re.findall(_ANNOTATION + r"(?:RequestParam|QueryParam)\b", params))
            == len(query)
            and not re.search(
                _ANNOTATION
                + r"(?:SpringQueryMap|QueryMap|BeanParam|ModelAttribute)\b|\b(?:Pageable|Sort)\b",
                params,
            )
        )
        if not query_known:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    method.file,
                    method.first,
                    "Annotated client query sources are not fully modeled: parameter names, mapping params or query-map/bean contents remain unknown.",
                )
            )
        headers = re.findall(
            _ANNOTATION
            + r'(?:RequestHeader|HeaderParam)\s*\(\s*(?:(?:value|name)\s*=\s*)?"([^"]+)"',
            params,
        )
        operations.append(
            _bind_contract(
                RestOperation(
                    source,
                    destination,
                    method.file,
                    method.first,
                    http_method,
                    path,
                    tuple(dict.fromkeys((*query, *mapping_query, *class_query, *method_query))),
                    tuple(headers),
                    query_known=query_known,
                    response_type=method.return_type,
                    column=method.column,
                    routing_sources=tuple(
                        excerpt
                        for annotation in method.annotations
                        if annotation.name in {spring or jax, "Path"}
                        for excerpt in source_excerpt(
                            target,
                            method.file,
                            annotation.line,
                            source,
                            end_line=annotation.end_line or annotation.line,
                        )
                    ),
                ),
                resolver,
                value,
            )
        )
    return tuple(operations), bindings, tuple(coverage)


def _resolution_detail(config: dict[str, str], value: str, status: DestinationKind) -> str:
    if status is DestinationKind.INTERNAL:
        return "Selected configuration resolves a source-owned client to an internal service; invocation reachability is unknown."
    if status is DestinationKind.EXTERNAL:
        return "Selected deployment route explicitly identifies an external destination; contract ownership is evaluated separately."
    if configuration_barrier(config):
        return "Selected configuration contains unsupported imports, profile activation or configuration sources."
    if "MAZE_CONFLICT" in value:
        return "Selected configuration contains conflicting values at the same precedence."
    if "${" in value or "#{" in value:
        return "Client configuration has an unknown variable/property, a placeholder cycle or an unsupported expression."
    if not value:
        return "Client has no supported URL binding in the selected configuration."
    return "Literal client destination has no unique local owner or explicit external route."


def _literal_uri_substitution(call: JavaHttpCall, value: str) -> str | None:
    """Expand positional literals only where Spring encoding modes cannot differ."""
    first = {
        "getForObject": 2,
        "getForEntity": 2,
        "postForObject": 3,
        "postForEntity": 3,
        "put": 2,
        "delete": 1,
        "headForHeaders": 1,
        "optionsForAllow": 1,
        "exchange": 4,
    }.get(call.name)
    placeholders = tuple(re.finditer(r"\{[A-Za-z_][A-Za-z_0-9]*\}", value))
    if (
        first is None
        or not placeholders
        or re.search(r"[{}]", urlsplit(value).netloc)
        or re.search(r"[%\s]|[^\x00-\x7f]", value)
        or re.search(r"[{}]", re.sub(r"\{[A-Za-z_][A-Za-z_0-9]*\}", "", value))
    ):
        return None
    arguments = call.arguments[first:]
    if len(arguments) != len(placeholders):
        return None
    values = []
    for argument in arguments:
        literal = re.fullmatch(
            r'"([A-Za-z0-9._~-]*)"|\'([A-Za-z0-9._~-])\'|(-?(?:0|[1-9][0-9]*)|true|false)', argument
        )
        if literal is None:
            return None
        scalar = next(v for v in literal.groups() if v is not None)
        if literal[3] is not None and scalar not in {"true", "false"}:
            if len(scalar) > 11 or not -(2**31) <= int(scalar) < 2**31:
                return None
            scalar = str(int(scalar))
        if scalar in {".", ".."}:
            return None
        values.append(scalar)
    substitutions = iter(values)
    return re.sub(r"\{[A-Za-z_][A-Za-z_0-9]*\}", lambda _: next(substitutions), value)


_FLUENT_RECEIVERS = {HttpReceiverKind.WEBCLIENT, HttpReceiverKind.RESTCLIENT}
_METHOD_ONLY_RECEIVERS = _FLUENT_RECEIVERS | {HttpReceiverKind.HTTP_SERVICE}
SEGMENT_TEMPLATE = re.compile(r"\{[\w.-]+\}")


def _fluent_url(value: str | None) -> tuple[str, str | None]:
    if not value or "${" in value or "#{" in value:
        return "", None
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if not parsed.hostname or "{" in parsed.netloc or "}" in parsed.netloc or port == 0:
            return "", None
    except ValueError:
        return "", None
    path = parsed.path or "/"
    if any(
        "{" in part or "}" in part
        for part in path.split("/")
        if not SEGMENT_TEMPLATE.fullmatch(part)
    ):
        return value, None
    return value, path


def _http_service_url(candidate: JavaHttpCall, config: dict[str, str]) -> tuple[str, str | None]:
    service = candidate.service_route
    if service is None or service.route is None:
        return "", None
    route = service.route
    base = candidate.destination
    if service.group is not None:
        if not re.fullmatch(r"[\w.-]+", service.group) or configuration_barrier(config):
            return "", None
        base = expand(config, config.get(f"spring.http.serviceclient.{service.group}.base-url", ""))
    if base is None or any(c.isspace() for c in route + base) or route.startswith("//"):
        return "", None
    if re.match(r"https?://", route):
        return _fluent_url(route)
    if ":" in route or not re.fullmatch(r"https?://[^/\s?#{}]+(?:/[^?#{}]*)?", base):
        return "", None
    value = base.rstrip("/") + "/" + route.lstrip("/") if route else base
    return _fluent_url(value)


def _programmatic_calls(
    candidates: tuple[JavaHttpCall, ...],
    source: str,
    resolver: ServiceResolver,
    relative: Path,
) -> tuple[tuple[RestOperation, ...], tuple[HttpClientBinding, ...], tuple[CoverageIssue, ...]]:
    operations: list[RestOperation] = []
    clients: list[HttpClientBinding] = []
    coverage: list[CoverageIssue] = []
    sites = Counter(c.line for c in candidates if c.receiver is not HttpReceiverKind.HTTP_SERVICE)
    for candidate in candidates:
        if candidate.receiver in _METHOD_ONLY_RECEIVERS:
            is_service = candidate.receiver is HttpReceiverKind.HTTP_SERVICE
            if is_service:
                value, path = _http_service_url(candidate, resolver.configs[source])
                check_id = "http-service-interface"
                detail = "Source registers a Spring HTTP Service proxy; invocation reachability is unknown."
                payload_gap = "Spring HTTP Service payload conversion and invocation arguments remain unresolved."
            else:
                value, path = _fluent_url(
                    candidate.destination if sites[candidate.line] == 1 else None
                )
                check_id = candidate.receiver.value + "-" + candidate.name
                reactive = candidate.receiver is HttpReceiverKind.WEBCLIENT
                client_name = "WebClient" if reactive else "RestClient"
                detail = f"Qualified source {client_name} request; execution and payload conversion remain unverified."
                payload_gap = (
                    "Qualified reactive WebClient request; reactive response, subscription and payload semantics remain unsupported."
                    if reactive
                    else "Qualified RestClient request; request and response payload semantics remain unsupported."
                )
            destination = resolver.resolve(source, value) if value else None
            status = (
                resolver.destination_kind(source, value, destination)
                if is_service and value
                else DestinationKind.INTERNAL
                if destination is not None
                else DestinationKind.UNKNOWN
            )
            clients.append(
                HttpClientBinding(
                    source,
                    destination,
                    relative.as_posix(),
                    candidate.line,
                    check_id,
                    candidate.column,
                    destination_kind=status,
                    resolution_detail=detail,
                    receiver=candidate.receiver,
                )
            )
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    candidate.line,
                    payload_gap,
                    column=candidate.column,
                    call_name=candidate.name,
                )
            )
            operations.append(
                _bind_contract(
                    RestOperation(
                        source,
                        destination,
                        relative.as_posix(),
                        candidate.line,
                        candidate.method or "*",
                        path,
                        response_kind=JavaResponseKind.CALL,
                        column=candidate.column,
                        call_name=candidate.name,
                        receiver=candidate.receiver,
                        path_uncertain=path is not None and "{" in path,
                        method_only=True,
                    ),
                    resolver,
                    value,
                )
            )
            continue
        if candidate.name not in {
            "exchange",
            "execute",
            "patchForObject",
            "retrieve",
            "bodyToMono",
            "bodyToFlux",
            "exchangeToMono",
            "exchangeToFlux",
        }:
            continue
        if candidate.name == "exchange" and candidate.method is not None:
            continue
        if candidate.name == "exchange":
            exchange_arguments = candidate.arguments
            literal = _LITERAL.fullmatch(exchange_arguments[0]) if exchange_arguments else None
            destination_value = candidate.destination or (literal[1] if literal else None)
            destination = resolver.resolve(source, destination_value) if destination_value else None
            clients.append(
                HttpClientBinding(
                    source,
                    destination,
                    relative.as_posix(),
                    candidate.line,
                    "rest-exchange",
                    candidate.column,
                )
            )
        coverage.append(
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                relative.as_posix(),
                candidate.line,
                "REST exchange response-contract/reactive call analysis is unsupported; exchange destination evidence is retained when resolvable."
                if candidate.name not in {"execute", "patchForObject"}
                else "Recognized HTTP client method is outside supported request/response analysis.",
                column=candidate.column,
                call_name=candidate.name,
            )
        )
    for candidate in candidates:
        if candidate.receiver in _METHOD_ONLY_RECEIVERS:
            continue
        if (
            candidate.name == "exchange"
            and candidate.method is None
            or candidate.name
            in {
                "execute",
                "patchForObject",
                "retrieve",
                "bodyToMono",
                "bodyToFlux",
                "exchangeToMono",
                "exchangeToFlux",
            }
        ):
            continue
        call_arguments = candidate.arguments
        call_name = candidate.name
        response_index = (
            3
            if call_name == "exchange"
            else 1
            if call_name.startswith("get")
            else 2
            if call_name.startswith("post")
            else None
        )
        if not call_arguments or (
            response_index is not None and len(call_arguments) <= response_index
        ):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    candidate.line,
                    "Recognized RestTemplate call arguments could not be extracted.",
                    column=candidate.column,
                    call_name=call_name,
                )
            )
            continue
        literal = _LITERAL.fullmatch(call_arguments[0])
        value = candidate.destination or (literal[1] if literal else "")
        value = expand(resolver.configs[source], value)
        symbolic_path = any(not d.path_known for d in candidate.destinations)
        template = bool(
            re.search(r"[{}]", value.replace("{maze_dynamic}", "") if symbolic_path else value)
        )
        if template and not symbolic_path and candidate.default_uri_handler:
            expanded = _literal_uri_substitution(candidate, value)
            if expanded is not None:
                value = expanded
                template = False
        parsed = urlsplit(value)
        path = (parsed.path or "/") if value and (not template or symbolic_path) else None
        path_uncertain = template or symbolic_path
        if symbolic_path:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    relative.as_posix(),
                    candidate.line,
                    "RestTemplate destination authority retained; symbolic path suffix remains unresolved.",
                    column=candidate.column,
                    call_name=call_name,
                )
            )
        if template:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    relative.as_posix(),
                    candidate.line,
                    "RestTemplate URI template substitutions are not resolved.",
                    column=candidate.column,
                    call_name=call_name,
                )
            )
        response = (
            re.fullmatch(r"([\w.]+)\s*\.\s*class", call_arguments[response_index])
            if response_index is not None
            else None
        )
        if response_index is not None and response is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    relative.as_posix(),
                    candidate.line,
                    "RestTemplate response Class argument is not a supported literal.",
                    column=candidate.column,
                    call_name=call_name,
                )
            )
        operations.append(
            _bind_contract(
                RestOperation(
                    source,
                    resolver.resolve(source, value) if value else None,
                    relative.as_posix(),
                    candidate.line,
                    candidate.method
                    or {
                        "put": "PUT",
                        "delete": "DELETE",
                        "headForHeaders": "HEAD",
                        "optionsForAllow": "OPTIONS",
                    }.get(call_name, "GET" if call_name.startswith("get") else "POST"),
                    path,
                    tuple(name for name, _ in parse_qsl(parsed.query, keep_blank_values=True)),
                    query_known=bool(literal) and not template,
                    response_type=response[1] if response else None,
                    response_kind=JavaResponseKind.CALL,
                    column=candidate.column,
                    call_name=call_name,
                    path_uncertain=path_uncertain,
                ),
                resolver,
                value,
            )
        )
    return tuple(operations), tuple(clients), tuple(coverage)


def extract_rest(
    target: Path,
    services: tuple[Service, ...],
    java: JavaFacts,
    *,
    cache: ExtractionCache | None = None,
) -> RestExtraction:
    """Extract supported literals without resolving Java dataflow or executing code."""
    target = target.resolve()
    inventory = services
    resolver = ServiceResolver(
        {s.name: read_config(target / s.root, cache=cache) for s in inventory},
        aliases=service_aliases(target, inventory, cache=cache),
        blocked_aliases=frozenset(
            s.name for s in read_compose(target, cache=cache).services if s.root is None
        ),
        cache=cache,
    )
    operations: list[RestOperation] = []
    coverage: list[CoverageIssue] = []
    clients: list[HttpClientBinding] = []
    for file in sorted(target.rglob("*.java")):
        relative = file.relative_to(target)
        if ignored(relative.parts, hidden=False):
            continue
        source = owner(relative.as_posix(), inventory)
        original = file.read_text()
        text = _uncomment(original)
        code = _QUOTED.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
        if source is None:
            detected = (
                _REST.search(code) or _CLIENT.search(code) or re.search(r"\.exchange\s*\(", code)
            )
            if detected:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.AMBIGUOUS_SERVICE,
                        relative.as_posix(),
                        text.count("\n", 0, detected.start()) + 1,
                        "No owning service was discovered for recognized REST client source.",
                    )
                )
            continue
        candidates: list[JavaHttpCall] = []
        for call in java.http_calls:
            if call.file != relative.as_posix():
                continue
            alternatives = tuple(
                replace(call, destination=evidence.value, destinations=(evidence,))
                for evidence in call.destinations
                if evidence.kind == "proven"
            )
            candidates.extend(alternatives or (call,))
        calls, bindings, gaps = _programmatic_calls(tuple(candidates), source, resolver, relative)
        operations.extend(calls)
        clients.extend(bindings)
        coverage.extend(gaps)
        for declaration in java.clients:
            if declaration.file != relative.as_posix():
                continue
            declared, bindings, gaps = _ast_client(
                declaration, source, resolver, declaration.qualified_name, target=target
            )
            operations.extend(declared)
            clients.extend(bindings)
            coverage.extend(gaps)
    capabilities, applicability_coverage = extraction_capabilities(
        target,
        inventory,
        source_files=cache.captured_hashes
        if cache is not None and cache.target == target
        else None,
    )
    sites = Counter(
        (c.file, c.line) for c in java.http_calls if c.receiver is not HttpReceiverKind.HTTP_SERVICE
    )
    witnesses = []
    for call in (
        replace(original, destination=evidence.value)
        for original in java.http_calls
        for evidence in original.destinations
        if evidence.kind == "proven"
    ):
        source = owner(call.file, inventory)
        if (
            source is None
            or sites[call.file, call.line] != 1
            or call.receiver not in _FLUENT_RECEIVERS | {HttpReceiverKind.SUPPORTED}
            or call.name
            not in {"getForObject", "exchange", "retrieve", "exchangeToMono", "exchangeToFlux"}
            or not call.arguments
            and call.receiver not in _FLUENT_RECEIVERS
        ):
            continue
        value = call.destination or (
            literal_destination(call.arguments[0]) if call.arguments else None
        )
        if call.receiver in _FLUENT_RECEIVERS:
            value, _ = _fluent_url(value)
            value = value or None
        destination = resolver.resolve(source, value) if value is not None else None
        if destination is not None and value is not None:
            witnesses.append(
                HttpDestinationWitness(
                    source,
                    destination,
                    call.file,
                    call.line,
                    call.column,
                    call.name,
                    hashlib.sha256(value.encode()).hexdigest(),
                )
            )
    return RestExtraction(
        tuple(operations),
        (*coverage, *applicability_coverage),
        clients=tuple(clients),
        capabilities=capabilities,
        destination_witnesses=tuple(witnesses),
    )


def verify_destinations(
    target: Path, services: tuple[Service, ...], rest: RestExtraction, *, cache: ExtractionCache
) -> None:
    fluent_bindings = {
        (
            b.source,
            b.file,
            b.line,
            b.column,
            b.check_id.removeprefix(b.receiver.value + "-"),
            b.destination,
        )
        for b in rest.clients
        if b.receiver in _FLUENT_RECEIVERS
        and b.check_id.startswith(b.receiver.value + "-")
        and b.destination is not None
    }
    if fluent_bindings - {
        (w.source, w.file, w.line, w.column, w.name, w.destination)
        for w in rest.destination_witnesses
    }:
        raise ValueError("Prepared fluent HTTP binding lacks a source destination witness")
    if not rest.destination_witnesses:
        return
    from orchestrator.core.java.extraction import source_witness_facts

    identity = source_identity(target)
    facts = source_witness_facts(
        target, services, frozenset(w.file for w in rest.destination_witnesses), cache
    )
    resolver = ServiceResolver(
        {s.name: read_config(target / s.root, cache=cache) for s in services},
        aliases=service_aliases(target, services, cache=cache),
        blocked_aliases=frozenset(
            s.name for s in read_compose(target, cache=cache).services if s.root is None
        ),
        cache=cache,
    )
    qualified = (
        {
            (op.source, op.file, op.line, op.column, op.call_name)
            for op in rest.operations
            if op.receiver is HttpReceiverKind.SUPPORTED
        }
        | {
            (b.source, b.file, b.line, b.column, "exchange")
            for b in rest.clients
            if b.check_id == "rest-exchange" and b.receiver is HttpReceiverKind.SUPPORTED
        }
        | {
            (b.source, b.file, b.line, b.column, b.check_id.removeprefix(b.receiver.value + "-"))
            for b in rest.clients
            if b.receiver in _FLUENT_RECEIVERS and b.check_id.startswith(b.receiver.value + "-")
        }
    )
    for witness in rest.destination_witnesses:
        if (
            witness.source,
            witness.file,
            witness.line,
            witness.column,
            witness.name,
        ) not in qualified:
            raise ValueError("Prepared destination witness lacks a qualified HTTP receiver")
        text = _uncomment((target / witness.file).read_text())
        lines = text.splitlines(keepends=True)
        if (
            witness.line > len(lines)
            or witness.column < 1
            or owner(witness.file, services) != witness.source
        ):
            raise ValueError(
                "Prepared destination witness has invalid source ownership or location"
            )
        prefix = (
            lines[witness.line - 1]
            .encode("utf-16-le")[: (witness.column - 1) * 2]
            .decode("utf-16-le")
        )
        start = sum(len(line) for line in lines[: witness.line - 1]) + len(prefix)
        matching = [
            c
            for c in facts.http_calls
            if (c.file, c.line, c.column, c.name)
            == (witness.file, witness.line, witness.column, witness.name)
        ]
        fluent = len(matching) == 1 and matching[0].receiver in _FLUENT_RECEIVERS
        source_line = _QUOTED.sub(lambda m: " " * len(m[0]), lines[witness.line - 1])
        names = (
            r"\b(?:retrieve|exchange|exchangeToMono|exchangeToFlux)\s*\("
            if fluent
            else r"\b(?:getForObject|getForEntity|postForObject|postForEntity|put|delete|headForHeaders|optionsForAllow|exchange|execute|patchForObject|retrieve|bodyToMono|bodyToFlux)\s*\("
        )
        if len(re.findall(names, source_line)) != 1:
            raise ValueError("Prepared destination witness has ambiguous same-line HTTP sites")
        candidate = re.match(re.escape(witness.name) + r"\s*\(", text[start:])
        args = _arguments(text, start + candidate.end()) if candidate else None
        values = (
            tuple(d.value for d in matching[0].destinations if d.kind == "proven")
            or (
                matching[0].destination or (literal_destination(args[0].strip()) if args else None),
            )
            if len(matching) == 1
            else ()
        )
        if not any(
            value is not None
            and hashlib.sha256(value.encode()).hexdigest() == witness.argument_sha256
            and resolver.resolve(witness.source, value) == witness.destination
            for value in values
        ):
            raise ValueError("Prepared destination witness disagrees with source/configuration")
    if source_identity(target) != identity:
        raise ValueError("Prepared destination source changed during verification")


def _enrich_payloads(
    operation: RestOperation, candidates: list[JavaResponse], requests: list[JavaRequest]
) -> RestOperation:
    response_type: str | None
    if operation.response_kind is JavaResponseKind.CALL and operation.response_type is None:
        candidates = []
    if candidates:
        width = min(reference.last - reference.first for reference in candidates)
        types = {
            reference.type for reference in candidates if reference.last - reference.first == width
        }
        response_type = next(iter(types)) if len(types) == 1 else "?ambiguous"
    else:
        response_type = "?" + operation.response_type if operation.response_type else None
    media_selections = {reference.media for reference in candidates}
    response_media = next(iter(media_selections)) if len(media_selections) == 1 else None
    if requests:
        width = min(r.last - r.first for r in requests)
        signatures = {(r.type, r.present, r.media) for r in requests if r.last - r.first == width}
    else:
        signatures = set()
    request_type, present, media = (
        next(iter(signatures)) if len(signatures) == 1 else (None, None, None)
    )
    return replace(
        operation,
        response_type=response_type,
        request_type=request_type,
        request_present=present,
        request_media=media,
        response_media=response_media,
        request_body_known=present is not None,
    )


def with_java_facts(rest: RestExtraction, java: JavaFacts) -> RestExtraction:
    """Resolve response types by source locations, never guessing from simple names."""
    operations = []
    identities = {(c.file, c.line, c.column, c.name): c.receiver for c in java.http_calls}

    def receiver(file: str, line: int, column: int, name: str) -> HttpReceiverKind:
        return identities.get((file, line, column, name), HttpReceiverKind.UNKNOWN)

    response_index: dict[tuple[str, int, int, JavaResponseKind], list[JavaResponse]] = defaultdict(
        list
    )
    request_index: dict[tuple[str, int, int, JavaResponseKind], list[JavaRequest]] = defaultdict(
        list
    )
    for reference in java.responses:
        response_index[(reference.file, reference.first, reference.column, reference.kind)].append(
            reference
        )
    for request in java.requests:
        request_index[(request.file, request.first, request.column, request.kind)].append(request)
    declared_identities = {(m.file, m.first, m.column) for m in java.client_methods}
    # repository.delete(x) shares a name with RestTemplate.delete; a recorded data access wins.
    accesses = {(a.file, a.line, a.column) for a in java.data_access}
    coverage = [
        issue
        for issue in rest.coverage
        if issue.call_name is None
        or receiver(issue.file, issue.line, issue.column, issue.call_name)
        is not HttpReceiverKind.OTHER
        and (issue.file, issue.line, issue.column) not in accesses
    ]

    clients = []
    for binding in rest.clients:
        if binding.check_id != "rest-exchange":
            clients.append(binding)
            continue
        kind = receiver(binding.file, binding.line, binding.column, "exchange")
        if kind is HttpReceiverKind.OTHER:
            continue
        clients.append(
            replace(
                binding,
                receiver=kind,
                destination=binding.destination if kind is HttpReceiverKind.SUPPORTED else None,
            )
        )
    for operation in rest.operations:
        if operation.method_only and operation.receiver in _METHOD_ONLY_RECEIVERS:
            if (
                receiver(
                    operation.file, operation.line, operation.column, operation.call_name or ""
                )
                is operation.receiver
            ):
                operations.append(operation)
            continue
        if (
            operation.response_kind is JavaResponseKind.DECLARATION
            and (operation.file, operation.line, operation.column) not in declared_identities
        ):
            continue
        if operation.response_kind is JavaResponseKind.CALL:
            kind = receiver(
                operation.file, operation.line, operation.column, operation.call_name or ""
            )
            if kind is HttpReceiverKind.OTHER or (
                kind is HttpReceiverKind.UNKNOWN
                and (operation.file, operation.line, operation.column) in accesses
            ):
                continue
            operation = replace(operation, receiver=kind)
            if kind is HttpReceiverKind.UNKNOWN:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        operation.file,
                        operation.line,
                        "HTTP receiver type is unresolved; no REST binding or topology edge is established.",
                        column=operation.column,
                        call_name=operation.call_name,
                    )
                )
                operation = replace(operation, destination=None, path=None)

        identity = (operation.file, operation.line, operation.column, operation.response_kind)
        enriched = _enrich_payloads(
            operation, response_index.get(identity, []), request_index.get(identity, [])
        )
        if operation.response_kind is JavaResponseKind.DECLARATION and (
            enriched.response_type is None or enriched.response_type.startswith("?")
        ):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA,
                    operation.file,
                    operation.line,
                    "Configured client declaration retains destination evidence; response type or reactive payload semantics remain unresolved.",
                )
            )
        operations.append(enriched)
    extracted_declarations = {
        (op.file, op.line, op.column)
        for op in operations
        if op.response_kind is JavaResponseKind.DECLARATION
    }
    for method in java.client_methods:
        if (method.file, method.first, method.column) not in extracted_declarations:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    method.file,
                    method.first,
                    "AST-recognized client method has no supported HTTP operation; its contract was not checked.",
                    column=method.column,
                    call_name=method.name,
                )
            )
    return replace(
        rest,
        operations=tuple(dict.fromkeys(operations)),
        coverage=tuple(dict.fromkeys((*coverage, *java.coverage))),
        clients=tuple(clients),
        dtos=java.dtos,
        controllers=java.controllers,
        endpoints=java.endpoints,
        loops=java.loops,
        payloads=java.payloads,
    )


async def rest_facts(target: Path, *, cache: ExtractionCache | None = None) -> RestExtraction:
    """Reuse normalized Java/HTTP facts in prepared jobs, otherwise parse source."""
    if cache is not None and cache.target == target:
        async with cache.rest_lock:
            cache.verify_java_context()
            if cache.rest is None:
                services = discover_services(target, cache=cache)
                java = await extract_java(target, services, cache=cache)
                cache.rest = with_java_facts(
                    extract_rest(target, services, java, cache=cache), java
                )
            return cache.rest
    services = discover_services(target, cache=cache)
    java = await extract_java(target, services, cache=cache)
    return with_java_facts(extract_rest(target, services, java, cache=cache), java)
