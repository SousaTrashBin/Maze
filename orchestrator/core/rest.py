"""Bounded Java REST call extraction; unsupported expressions remain coverage gaps."""

import re
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from orchestrator.core.compose import read_compose
from orchestrator.core.config import read_config
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_facts import (
    JavaController,
    JavaDto,
    JavaEndpoint,
    JavaFacts,
    JavaLoopCall,
    JavaPayload,
    JavaResponseKind,
    extract_java,
)
from orchestrator.core.resolution import PROPERTY_PLACEHOLDER, ServiceResolver
from orchestrator.core.services import IGNORED, Service, discover_services, owner, service_aliases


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


@dataclass(frozen=True, slots=True)
class HttpClientBinding:
    source: str
    destination: str | None
    file: str
    line: int
    check_id: str = "annotated-http-client"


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
_INTERFACE = re.compile(r"\binterface\s+\w+\b(?P<header>[^{};]*)\{")
_METHOD = re.compile(
    r"(?P<annotations>(?:@[\w$.]+(?:\([^;]*?\))?\s*)+)"
    r"(?P<return>[\w.<>\[\], ?]+)\s+\w+\s*\((?P<params>[^;]*?)\)\s*"
    r"(?:throws\s+[\w.]+(?:\s*,\s*[\w.]+)*\s*)?;",
)
_MAPPING = re.compile(_ANNOTATION + r"(Get|Post|Put|Delete|Patch)Mapping\b(?:\(([^)]*)\))?")
_HTTP = re.compile(_ANNOTATION + r"(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b")
_PATH = re.compile(_ANNOTATION + r"Path\b\s*\((?P<args>[^)]*)\)")
_CLASS_MAPPING = re.compile(_ANNOTATION + r"RequestMapping\b\s*(?:\((?P<args>[^)]*)\))?")
_LITERAL = re.compile(r'"([^"\\]*)"')


def _expand(config: dict[str, str], value: str) -> str:
    return PROPERTY_PLACEHOLDER.sub(
        lambda m: config.get(m[1], m[2] if m[2] is not None else m[0]), value
    )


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


def _client_url(arguments: str, kind: str, config: dict[str, str]) -> tuple[str, bool]:
    target_expression = next(
        (
            expression
            for name in ("name", "value", "configKey")
            if (expression := _named_attribute(arguments, name)) is not None
        ),
        arguments.strip(),
    )
    target_literal = _LITERAL.fullmatch(target_expression)
    target = target_literal[1] if target_literal else ""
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
            )
            if key in config
        }
        if len(overrides) > 1:
            return "", True
        if overrides:
            value = overrides.pop()
            unresolved = False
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


def extract_rest(target: Path, services: tuple[Service, ...] | None = None) -> RestExtraction:
    """Extract supported literals without resolving Java dataflow or executing code."""
    target = target.resolve()
    inventory = discover_services(target) if services is None else services
    resolver = ServiceResolver(
        {s.name: read_config(target / s.root) for s in inventory},
        aliases=service_aliases(target, inventory),
        blocked_aliases=frozenset(
            s.name.lower() for s in read_compose(target).services if s.root is None
        ),
    )
    operations: list[RestOperation] = []
    coverage: list[CoverageIssue] = []
    clients: list[HttpClientBinding] = []
    for file in sorted(target.rglob("*.java")):
        relative = file.relative_to(target)
        if any(part in IGNORED for part in relative.parts):
            continue
        source = owner(relative.as_posix(), inventory)
        text = _uncomment(file.read_text())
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
        for unsupported in re.finditer(r"\.(?:exchange|retrieve|bodyToMono|bodyToFlux)\s*\(", code):
            if unsupported[0].startswith(".exchange"):
                exchange_arguments = _arguments(text, unsupported.end())
                literal = _LITERAL.fullmatch(exchange_arguments[0]) if exchange_arguments else None
                destination = resolver.resolve(source, literal[1]) if literal else None
                clients.append(
                    HttpClientBinding(
                        source,
                        destination,
                        relative.as_posix(),
                        text.count("\n", 0, unsupported.start()) + 1,
                        "rest-exchange",
                    )
                )
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    text.count("\n", 0, unsupported.start()) + 1,
                    "REST exchange response-contract/reactive call analysis is unsupported; exchange destination evidence is retained when resolvable.",
                )
            )
        for match in _REST.finditer(code):
            if match["call"] in {"put", "delete", "headForHeaders", "optionsForAllow"}:
                receiver = re.search(r"\b(\w+)\s*$", code[: match.start()])
                if receiver is None or not re.search(
                    r"\b(?:RestTemplate|RestOperations)\s+" + re.escape(receiver[1]) + r"\b", code
                ):
                    continue
            call_arguments = _arguments(text, match.end())
            call_name = match["call"]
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
                        text.count("\n", 0, match.start()) + 1,
                        "Recognized RestTemplate call arguments could not be extracted.",
                    )
                )
                continue
            literal = _LITERAL.fullmatch(call_arguments[0])
            value = literal[1] if literal else ""
            for _ in range(10):
                expanded = PROPERTY_PLACEHOLDER.sub(
                    lambda m, source=source: resolver.configs[source].get(
                        m[1], m[2] if m[2] is not None else m[0]
                    ),
                    value,
                )
                if expanded == value:
                    break
                value = expanded
            parsed = urlsplit(value)
            template = bool(re.search(r"[{}]", value))
            path = parsed.path or "/" if literal and not template else None
            if template:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        relative.as_posix(),
                        text.count("\n", 0, match.start()) + 1,
                        "RestTemplate URI template substitutions are not resolved.",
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
                        text.count("\n", 0, match.start()) + 1,
                        "RestTemplate response Class argument is not a supported literal.",
                    )
                )
            operations.append(
                RestOperation(
                    source,
                    resolver.resolve(source, value) if value else None,
                    relative.as_posix(),
                    text.count("\n", 0, match.start()) + 1,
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
                    call_name=call_name,
                )
            )
        client = _CLIENT.search(code)
        if client is None:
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
        value, unresolved_url = _client_url(arguments, client["kind"], config)
        destination = resolver.resolve(source, value) if value else None
        clients.append(
            HttpClientBinding(
                source, destination, relative.as_posix(), text.count("\n", 0, client.start()) + 1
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
                )
            )
    return RestExtraction(tuple(operations), tuple(coverage), clients=tuple(clients))


def extract_rest_operations(
    target: Path, services: tuple[Service, ...] | None = None
) -> tuple[RestOperation, ...]:
    return extract_rest(target, services).operations


def with_java_facts(rest: RestExtraction, java: JavaFacts) -> RestExtraction:
    """Resolve response types by source locations, never guessing from simple names."""
    operations = []
    for operation in rest.operations:
        response_type: str | None
        candidates = [
            reference
            for reference in java.responses
            if reference.file == operation.file
            and reference.kind is operation.response_kind
            and reference.first <= operation.line <= reference.last
            and not (
                operation.response_kind is JavaResponseKind.CALL and operation.response_type is None
            )
        ]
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
        requests = [
            r
            for r in java.requests
            if r.file == operation.file
            and r.kind is operation.response_kind
            and r.first <= operation.line <= r.last
        ]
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
    return replace(
        rest,
        operations=tuple(operations),
        coverage=(*rest.coverage, *java.coverage),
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
            if cache.rest is None:
                services = discover_services(target)
                cache.rest = with_java_facts(
                    extract_rest(target, services), await extract_java(target, services)
                )
            return cache.rest
    services = discover_services(target)
    return with_java_facts(extract_rest(target, services), await extract_java(target, services))
