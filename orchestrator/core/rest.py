"""Bounded Java REST call extraction; unsupported expressions remain coverage gaps."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from orchestrator.core.capabilities import ExtractionCapability, extraction_capabilities
from orchestrator.core.compose import read_compose
from orchestrator.core.config import read_config
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.deployment import DestinationKind, current_context
from orchestrator.core.java_facts import (
    HttpReceiverKind,
    JavaClient,
    JavaController,
    JavaDto,
    JavaEndpoint,
    JavaFacts,
    JavaLoopCall,
    JavaPayload,
    JavaRequest,
    JavaResponse,
    JavaResponseKind,
    extract_java,
)
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.resolution import ServiceResolver, expand
from orchestrator.core.services import IGNORED, Service, discover_services, owner, service_aliases
from orchestrator.core.source import source_excerpt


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
_INTERFACE = re.compile(r"\binterface\s+(?P<name>\w+)\b(?P<header>[^{};]*)\{")
_METHOD = re.compile(
    r"(?P<annotations>(?:@[\w$.]+(?:\([^;]*?\))?\s*)+)"
    r"(?P<return>[\w.<>\[\], ?]+)\s+(?P<name>\w+)\s*\((?P<params>[^;]*?)\)\s*"
    r"(?:throws\s+[\w.]+(?:\s*,\s*[\w.]+)*\s*)?;",
)
_MAPPING = re.compile(_ANNOTATION + r"(Get|Post|Put|Delete|Patch)Mapping\b(?:\(([^)]*)\))?")
_HTTP = re.compile(_ANNOTATION + r"(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b")
_PATH = re.compile(_ANNOTATION + r"Path\b\s*\((?P<args>[^)]*)\)")
_CLASS_MAPPING = re.compile(_ANNOTATION + r"RequestMapping\b\s*(?:\((?P<args>[^)]*)\))?")
_LITERAL = re.compile(r'"([^"\\]*)"')
_CLIENT_TYPES = {
    "FeignClient": "org.springframework.cloud.openfeign.FeignClient",
    "RegisterRestClient": "org.eclipse.microprofile.rest.client.inject.RegisterRestClient",
}


def _qualified_client(code: str, annotation: re.Match[str]) -> bool:
    """Legacy literal extraction accepts explicit qualification only; AST resolves imports."""
    name = annotation["kind"]
    spelled = annotation[0].partition("(")[0].strip().removeprefix("@")
    if "." in spelled:
        return spelled == _CLIENT_TYPES[name]
    if re.search(r"\b(?:class|interface|enum|record)\s+" + name + r"\b", code):
        return False
    imports = set(re.findall(r"\bimport\s+([\w.]+\." + name + r")\s*;", code))
    return imports == {_CLIENT_TYPES[name]}


def _expand(config: dict[str, str], value: str) -> str:
    return expand(config, value)


def _uncomment(text: str) -> str:
    return _COMMENTS.sub(
        lambda m: m[0] if m[0].startswith(('"', "'")) else re.sub(r"[^\n]", " ", m[0]), text
    )


def _java_column(source: str, offset: int) -> int:
    """Return JavaParser's one-based UTF-16 column in the original source."""
    start = source.rfind("\n", 0, offset) + 1
    return len(source[start:offset].encode("utf-16-le", errors="surrogatepass")) // 2 + 1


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
                expanded = _expand(config, name)
                if expanded == name:
                    break
                name = expanded
            if not name or "${" in name or "#{" in name:
                known = False
            else:
                names.append(name)
    return tuple(dict.fromkeys(names)), known


def _annotation_arguments(match: re.Match[str], text: str) -> str:
    """Recover literal arguments using offsets from the masked code view."""
    first, last = match.span("args")
    return text[first:last] if first >= 0 else ""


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


def _declaration_start(code: str, end: int) -> int:
    """Bound an interface's annotation block by preceding Java declarations."""
    start = 0
    parentheses = 0
    for token in re.finditer(r"[(){};]", code[:end]):
        if token[0] == "(":
            parentheses += 1
        elif token[0] == ")":
            parentheses -= 1
        elif parentheses == 0:
            # Braces inside annotation argument lists belong to that annotation.
            start = token.end()
    return start


def _inherits(header: str) -> bool:
    """Generic type bounds are not inherited interface declarations."""
    depth = 0
    visible = []
    for character in header:
        if character == "<":
            depth += 1
        elif character == ">":
            depth -= 1
        elif depth == 0:
            visible.append(character)
    return re.search(r"\bextends\b", "".join(visible)) is not None


def _client_url(
    arguments: str, kind: str, config: dict[str, str], default_key: str = ""
) -> tuple[str, bool]:
    if "maze.unsupported-config" in config:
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
        elif expression is None and "maze.selected-context" in config:
            return "", True
    for _ in range(10):
        expanded = _expand(config, value)
        if expanded == value:
            break
        value = expanded
    return value, unresolved or "${" in value or "#{" in value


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
    from orchestrator.core.cache import CURRENT_EXTRACTION

    cache = CURRENT_EXTRACTION.get()
    context = current_context(cache.target) if cache else None
    if (
        context is None
        or "maze.selected-context" not in resolver.configs[call.source]
        or "maze.unsupported-config" in resolver.configs[call.source]
        or "://" not in value
        or any(token in value for token in ("${", "#{"))
    ):
        return call
    parsed = urlsplit(value)
    routes = context.matching_routes(
        parsed._replace(path=call.path or parsed.path, query="", fragment="").geturl()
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
                "Client URL is not a complete literal or configured URL is unresolved/ambiguous; destination and base path remain unresolved.",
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
                    client.file,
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
                    client.file,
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
                    client.file,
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
                            client.file,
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
    if "maze.unsupported-config" in config:
        return "Selected configuration contains unsupported imports, profile activation or configuration sources."
    if "MAZE_CONFLICT" in value:
        return "Selected configuration contains conflicting values at the same precedence."
    if "${" in value or "#{" in value:
        return "Client configuration has an unknown variable/property, a placeholder cycle or an unsupported expression."
    if not value:
        return "Client has no supported URL binding in the selected configuration."
    return "Literal client destination has no unique local owner or explicit external route."


@dataclass(frozen=True, slots=True)
class _HttpCandidate:
    line: int
    column: int
    name: str
    arguments: tuple[str, ...] | None


def _http_candidates(
    original: str, text: str, code: str, file: str, java: JavaFacts | None
) -> tuple[_HttpCandidate, ...]:
    if java is not None:
        return tuple(
            _HttpCandidate(call.line, call.column, call.name, call.arguments)
            for call in java.http_calls
            if call.file == file
        )
    # Raw extraction remains a conservative convenience API; analyzed facts use AST calls.
    candidates = []
    for match in re.finditer(
        _REST.pattern
        + r"|\.(?P<unsupported>exchange|execute|patchForObject|retrieve|bodyToMono|bodyToFlux)\s*\(",
        code,
    ):
        name = match["call"] or match["unsupported"]
        if name in {"put", "delete", "headForHeaders", "optionsForAllow"}:
            receiver = re.search(r"\b(\w+)\s*$", code[: match.start()])
            if receiver is None or not re.search(
                r"\b(?:RestTemplate|RestOperations)\s+" + re.escape(receiver[1]) + r"\b", code
            ):
                continue
        offset = match.start("call" if match["call"] else "unsupported")
        candidates.append(
            _HttpCandidate(
                text.count("\n", 0, offset) + 1,
                _java_column(original, offset),
                name,
                _arguments(text, match.end()),
            )
        )
    return tuple(candidates)


def extract_rest(
    target: Path, services: tuple[Service, ...] | None = None, java: JavaFacts | None = None
) -> RestExtraction:
    """Extract supported literals without resolving Java dataflow or executing code."""
    target = target.resolve()
    inventory = discover_services(target) if services is None else services
    resolver = ServiceResolver(
        {s.name: read_config(target / s.root) for s in inventory},
        aliases=service_aliases(target, inventory),
        blocked_aliases=frozenset(s.name for s in read_compose(target).services if s.root is None),
    )
    operations: list[RestOperation] = []
    coverage: list[CoverageIssue] = []
    clients: list[HttpClientBinding] = []
    for file in sorted(target.rglob("*.java")):
        relative = file.relative_to(target)
        if any(part in IGNORED for part in relative.parts):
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
        candidates = _http_candidates(original, text, code, relative.as_posix(), java)
        for candidate in candidates:
            if candidate.name not in {
                "exchange",
                "execute",
                "patchForObject",
                "retrieve",
                "bodyToMono",
                "bodyToFlux",
            }:
                continue
            if candidate.name == "exchange":
                exchange_arguments = candidate.arguments
                literal = _LITERAL.fullmatch(exchange_arguments[0]) if exchange_arguments else None
                destination = resolver.resolve(source, literal[1]) if literal else None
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
            if candidate.name in {
                "exchange",
                "execute",
                "patchForObject",
                "retrieve",
                "bodyToMono",
                "bodyToFlux",
            }:
                continue
            call_arguments = candidate.arguments
            call_name = candidate.name
            response_index = (
                1 if call_name.startswith("get") else 2 if call_name.startswith("post") else None
            )
            if (
                call_arguments is None
                or not call_arguments
                or (response_index is not None and len(call_arguments) <= response_index)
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
            value = literal[1] if literal else ""
            value = expand(resolver.configs[source], value)
            parsed = urlsplit(value)
            template = bool(re.search(r"[{}]", value))
            path = parsed.path or "/" if literal and not template else None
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
                        {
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
                    ),
                    resolver,
                    value,
                )
            )
        if java is not None:
            for declaration in java.clients:
                if declaration.file != relative.as_posix():
                    continue
                start = sum(
                    len(line) for line in code.splitlines(keepends=True)[: declaration.line - 1]
                )
                interface = _INTERFACE.search(code, start)
                package = re.search(r"\bpackage\s+([\w.]+)\s*;", code)
                key = (
                    ((package[1] + ".") if package else "") + interface["name"] if interface else ""
                )
                declared, bindings, gaps = _ast_client(
                    declaration, source, resolver, key, target=target
                )
                operations.extend(declared)
                clients.extend(bindings)
                coverage.extend(gaps)
            continue
        client = _CLIENT.search(code)
        if client is None:
            continue
        if not _qualified_client(code, client):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, client.start()) + 1,
                    "Client annotation requires explicit supported qualification or JavaParser import evidence; no REST binding or topology edge is established.",
                )
            )
            continue
        interface = _INTERFACE.search(code, client.end())
        if interface is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, client.start()) + 1,
                    "Recognized client interface declaration could not be parsed.",
                )
            )
            continue
        declaration_start = _declaration_start(code, interface.start())
        if client.start() < declaration_start:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, client.start()) + 1,
                    "Recognized client annotation does not belong to the selected interface declaration.",
                )
            )
            continue
        if _inherits(interface["header"]):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, client.start()) + 1,
                    "Inherited client methods are not extracted; directly declared methods are checked.",
                )
            )
        arguments = _annotation_arguments(client, text)
        config = resolver.configs[source]
        package = re.search(r"\bpackage\s+([\w.]+)\s*;", code)
        key = ((package[1] + ".") if package else "") + interface["name"]
        value, unresolved_url = _client_url(arguments, client["kind"], config, key)
        destination = resolver.resolve(source, value) if value else None
        clients.append(
            HttpClientBinding(
                source,
                destination,
                relative.as_posix(),
                text.count("\n", 0, client.start()) + 1,
                destination_kind=resolver.destination_kind(source, value, destination),
                resolution_detail="Bounded annotation and selected configuration resolution; invocation reachability is unknown.",
            )
        )
        if unresolved_url:
            coverage.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    relative.as_posix(),
                    text.count("\n", 0, client.start()) + 1,
                    "Client URL is not a complete literal or configured URL is unresolved/ambiguous; destination and base path remain unresolved.",
                )
            )
        class_paths = tuple(_PATH.finditer(code, declaration_start, interface.start()))
        class_path = (
            _literal_path(_annotation_arguments(class_paths[-1], text)) if class_paths else ""
        )
        spring_class = _CLASS_MAPPING.search(code, declaration_start, interface.start())
        if spring_class:
            class_path = _literal_path(_annotation_arguments(spring_class, text))
        feign_path = _named_attribute(arguments, "path")
        if feign_path is not None:
            literal_prefix = _LITERAL.fullmatch(feign_path)
            class_path = literal_prefix[1] if literal_prefix and class_path is not None else None
        if unresolved_url:
            class_path = None
        configured = value
        if "://" in configured and class_path is not None:
            class_path = "/".join(
                prefix
                for prefix in (urlsplit(configured).path.strip("/"), class_path.strip("/"))
                if prefix
            )
        elif "${" in configured:
            class_path = "${unresolved}"
        class_path, class_query, class_query_known = _route_uri(class_path)
        depth = 1
        body_end = len(text)
        for token in re.finditer(r"[{}]", code[interface.end() :]):
            if token[0] == "{":
                depth += 1
            elif token[0] == "}":
                depth -= 1
            if depth == 0:
                body_end = interface.end() + token.start()
                break
        for extra in _CLIENT.finditer(code, body_end):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, extra.start()) + 1,
                    "Additional client interfaces in one Java file are not extracted.",
                )
            )
        for method in _METHOD.finditer(code, interface.end(), body_end):
            first, last = method.span("annotations")
            annotations = text[first:last]
            annotation_code = code[first:last]
            spring = _MAPPING.search(annotation_code)
            jax = _HTTP.search(annotation_code)
            mapping_query: tuple[str, ...] = ()
            mapping_query_known = True
            if spring:
                http_method = spring[1].upper()
                first, last = spring.span(2)
                mapping_args = annotations[first:last] if first >= 0 else ""
                mapping_query, mapping_query_known = _mapping_queries(mapping_args, config)
                method_path = _literal_path(mapping_args)
            elif jax:
                http_method = jax[1]
                paths = tuple(_PATH.finditer(annotation_code))
                method_path = (
                    _literal_path(_annotation_arguments(paths[0], annotations))
                    if len(paths) == 1
                    else ""
                    if not paths
                    else None
                )
            else:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        relative.as_posix(),
                        text.count("\n", 0, method.start()) + 1,
                        "Client method HTTP annotation is outside supported literal mappings.",
                    )
                )
                continue
            method_path, method_query, method_query_known = _route_uri(method_path)
            path = (
                "/"
                + "/".join(p.strip("/") for p in (class_path, method_path) if p and p.strip("/"))
                if method_path is not None and class_path is not None
                else None
            )
            if path and "${" in path:
                path = None
            if path is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        relative.as_posix(),
                        text.count("\n", 0, method.start()) + 1,
                        "Client class-level or method path is unresolved or outside supported literal mappings.",
                    )
                )
            first, last = method.span("params")
            params = text[first:last]
            query = re.findall(
                _ANNOTATION
                + r'(?:RequestParam|QueryParam)\s*\(\s*(?:(?:value|name)\s*=\s*)?"([^"]+)"',
                params,
            )
            query_known = (
                mapping_query_known
                and class_query_known
                and method_query_known
                and len(re.findall(_ANNOTATION + r"(?:RequestParam|QueryParam)\b", params))
                == len(query)
                and not re.search(
                    r"@(?:[\w]+\.)*(?:SpringQueryMap|QueryMap|BeanParam|ModelAttribute)\b"
                    r"|\b(?:Pageable|Sort)\b",
                    params,
                )
            )
            if not query_known:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        relative.as_posix(),
                        text.count("\n", 0, method.start()) + 1,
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
                        relative.as_posix(),
                        text.count("\n", 0, method.start()) + 1,
                        http_method,
                        path,
                        tuple(dict.fromkeys((*query, *mapping_query, *class_query, *method_query))),
                        tuple(headers),
                        query_known=query_known,
                        response_type=method["return"].strip(),
                        column=_java_column(original, method.start("name")),
                    ),
                    resolver,
                    value,
                )
            )
    capabilities, applicability_coverage = extraction_capabilities(target, inventory)
    return RestExtraction(
        tuple(operations),
        (*coverage, *applicability_coverage),
        clients=tuple(clients),
        capabilities=capabilities,
    )


def extract_rest_operations(
    target: Path, services: tuple[Service, ...] | None = None
) -> tuple[RestOperation, ...]:
    return extract_rest(target, services).operations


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
    coverage = [
        issue
        for issue in rest.coverage
        if issue.call_name is None
        or receiver(issue.file, issue.line, issue.column, issue.call_name)
        is not HttpReceiverKind.OTHER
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
            binding if kind is HttpReceiverKind.SUPPORTED else replace(binding, destination=None)
        )
    for operation in rest.operations:
        if (
            operation.response_kind is JavaResponseKind.DECLARATION
            and (operation.file, operation.line, operation.column) not in declared_identities
        ):
            continue
        if operation.response_kind is JavaResponseKind.CALL:
            kind = receiver(
                operation.file, operation.line, operation.column, operation.call_name or ""
            )
            if kind is HttpReceiverKind.OTHER:
                continue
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

        response_type: str | None
        identity = (operation.file, operation.line, operation.column, operation.response_kind)
        candidates = response_index.get(identity, [])
        if operation.response_kind is JavaResponseKind.CALL and operation.response_type is None:
            candidates = []
        if candidates:
            width = min(reference.last - reference.first for reference in candidates)
            types = {
                reference.type
                for reference in candidates
                if reference.last - reference.first == width
            }
            response_type = next(iter(types)) if len(types) == 1 else "?ambiguous"
        else:
            response_type = "?" + operation.response_type if operation.response_type else None
        requests = request_index.get(identity, [])
        if requests:
            width = min(r.last - r.first for r in requests)
            signatures = {
                (r.type, r.present, r.media) for r in requests if r.last - r.first == width
            }
        else:
            signatures = set()
        request_type, present, media = (
            next(iter(signatures)) if len(signatures) == 1 else (None, None, None)
        )
        operations.append(
            replace(
                operation,
                response_type=response_type,
                request_type=request_type,
                request_present=present,
                request_media=media,
                request_body_known=present is not None,
            )
        )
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
        operations=tuple(operations),
        coverage=tuple(dict.fromkeys((*coverage, *java.coverage))),
        clients=tuple(clients),
        dtos=java.dtos,
        controllers=java.controllers,
        endpoints=java.endpoints,
        loops=java.loops,
        payloads=java.payloads,
    )


async def rest_facts(target: Path) -> RestExtraction:
    """Reuse normalized Java/HTTP facts in prepared jobs, otherwise parse source."""
    from orchestrator.core.cache import CURRENT_EXTRACTION

    cache = CURRENT_EXTRACTION.get()
    if cache is not None and cache.target == target:
        async with cache.rest_lock:
            cache.verify_java_context()
            if cache.rest is None:
                services = discover_services(target)
                java = await extract_java(target, services)
                cache.rest = with_java_facts(extract_rest(target, services, java), java)
            return cache.rest
    services = discover_services(target)
    java = await extract_java(target, services)
    return with_java_facts(extract_rest(target, services, java), java)
