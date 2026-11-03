"""Bounded proto3 contract parser; never invokes protoc or resolves imports."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import IGNORED, Service, discover_services, owner

TOKEN = re.compile(r'\s+|//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|[A-Za-z_][\w.]*|\d+|[{}();=]', re.S)
SCALARS = frozenset(
    {
        "double",
        "float",
        "int32",
        "int64",
        "uint32",
        "uint64",
        "sint32",
        "sint64",
        "fixed32",
        "fixed64",
        "sfixed32",
        "sfixed64",
        "bool",
        "string",
        "bytes",
    }
)
CODEGEN_OPTIONS = frozenset(
    {
        "java_package",
        "java_multiple_files",
        "java_outer_classname",
        "go_package",
        "csharp_namespace",
        "objc_class_prefix",
        "php_namespace",
        "ruby_package",
    }
)


@dataclass(frozen=True, slots=True)
class ProtoField:
    name: str
    number: int
    type: str
    label: str
    line: int


@dataclass(frozen=True, slots=True)
class ProtoMessage:
    name: str
    fields: tuple[ProtoField, ...]


@dataclass(frozen=True, slots=True)
class ProtoRpc:
    name: str
    request: str
    response: str
    request_stream: bool
    response_stream: bool
    line: int


@dataclass(frozen=True, slots=True)
class ProtoService:
    name: str
    methods: tuple[ProtoRpc, ...]


@dataclass(frozen=True, slots=True)
class ProtoContract:
    file: str
    owner: str
    package: str
    messages: tuple[ProtoMessage, ...]
    services: tuple[ProtoService, ...]


@dataclass(frozen=True, slots=True)
class ProtoParseResult:
    contract: ProtoContract | None
    coverage: tuple[CoverageIssue, ...] = ()


class UnsupportedProto(ValueError):
    pass


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens: list[tuple[str, int]] = []
        previous = 0
        line = 1
        for match in TOKEN.finditer(text):
            if text[previous : match.start()].strip():
                raise UnsupportedProto("Unsupported protobuf token or field option")
            line += text.count("\n", previous, match.start())
            previous = match.end()
            value = match[0]
            token_line = line
            line += value.count("\n")
            if value.isspace() or value.startswith(("//", "/*")):
                continue
            self.tokens.append((value, token_line))
            if len(self.tokens) > 100_000:
                raise UnsupportedProto("Protobuf token budget exceeded")
        if text[previous:].strip():
            raise UnsupportedProto("Unsupported trailing protobuf content")
        self.index = 0

    @property
    def value(self) -> str:
        return self.tokens[self.index][0] if self.index < len(self.tokens) else ""

    @property
    def line(self) -> int:
        return self.tokens[self.index][1] if self.index < len(self.tokens) else 1

    def take(self, expected: str | None = None) -> str:
        value = self.value
        if not value or (expected is not None and value != expected):
            raise UnsupportedProto(f"Expected {expected or 'declaration'}, found {value!r}")
        self.index += 1
        return value

    def identifier(self) -> str:
        value = self.take()
        if not re.fullmatch(r"[A-Za-z_]\w*", value):
            raise UnsupportedProto("Unsupported identifier")
        return value

    def message(self) -> ProtoMessage:
        name = self.identifier()
        self.take("{")
        fields = []
        while self.value != "}":
            line = self.line
            label = self.take() if self.value in {"optional", "repeated"} else "singular"
            kind = self.take()
            if kind in {
                "message",
                "enum",
                "oneof",
                "map",
                "reserved",
                "option",
                "extensions",
                "required",
            }:
                raise UnsupportedProto(f"Unsupported message construct: {kind}")
            field_name = self.identifier()
            self.take("=")
            number = self.take()
            if (
                not number.isdigit()
                or not 1 <= int(number) <= 536870911
                or 19000 <= int(number) <= 19999
            ):
                raise UnsupportedProto("Invalid field number")
            self.take(";")
            fields.append(ProtoField(field_name, int(number), kind, label, line))
        self.take("}")
        if len({f.number for f in fields}) != len(fields) or len({f.name for f in fields}) != len(
            fields
        ):
            raise UnsupportedProto("Duplicate message field")
        return ProtoMessage(name, tuple(fields))

    def service(self) -> ProtoService:
        name = self.identifier()
        self.take("{")
        methods = []
        while self.value != "}":
            line = self.line
            self.take("rpc")
            method = self.identifier()
            self.take("(")
            request_stream = self.value == "stream"
            if request_stream:
                self.take()
            request = self.take()
            self.take(")")
            self.take("returns")
            self.take("(")
            response_stream = self.value == "stream"
            if response_stream:
                self.take()
            response = self.take()
            self.take(")")
            self.take(";")
            methods.append(
                ProtoRpc(method, request, response, request_stream, response_stream, line)
            )
        self.take("}")
        if len({m.name for m in methods}) != len(methods):
            raise UnsupportedProto("Duplicate RPC method")
        return ProtoService(name, tuple(methods))


def parse_proto(
    path: Path, relative: str, owner: str, *, text: str | None = None
) -> ProtoParseResult:
    """Return typed facts or explicit coverage for unsupported source grammar."""
    if text is None:
        text = path.read_text(encoding="utf-8")
    parser: _Parser | None = None
    try:
        parser = _Parser(text)
        parser.take("syntax")
        parser.take("=")
        parser.take('"proto3"')
        parser.take(";")
        package = ""
        messages = []
        services = []
        while parser.value:
            declaration = parser.take()
            if declaration == "package" and not package:
                package = parser.take()
                if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", package):
                    raise UnsupportedProto("Invalid package")
                parser.take(";")
            elif declaration == "option":
                if parser.take() not in CODEGEN_OPTIONS:
                    raise UnsupportedProto("Unsupported semantic option")
                parser.take("=")
                value = parser.take()
                if value not in {"true", "false"} and not value.startswith('"'):
                    raise UnsupportedProto("Unsupported option value")
                parser.take(";")
            elif declaration == "message":
                messages.append(parser.message())
            elif declaration == "service":
                services.append(parser.service())
            else:
                raise UnsupportedProto(f"Unsupported declaration: {declaration}")
        if not package:
            raise UnsupportedProto("Missing package; RPC identity is unknown")
        if len({m.name for m in messages}) != len(messages) or len(
            {s.name for s in services}
        ) != len(services):
            raise UnsupportedProto("Duplicate declaration")
        names = {m.name for m in messages}

        def local(kind: str) -> bool:
            return kind in names or kind.removeprefix(package + ".") in names

        if any(
            f.type not in SCALARS and not local(f.type) for m in messages for f in m.fields
        ) or any(
            not local(kind)
            for s in services
            for rpc in s.methods
            for kind in (rpc.request, rpc.response)
        ):
            raise UnsupportedProto(
                "Unresolved message type; imports and external references are unsupported"
            )
        return ProtoParseResult(
            ProtoContract(relative, owner, package, tuple(messages), tuple(services))
        )
    except UnsupportedProto as exc:
        return ProtoParseResult(
            None,
            (
                CoverageIssue(
                    CoverageReason.UNSUPPORTED, relative, parser.line if parser else 1, str(exc)
                ),
            ),
        )


@dataclass(frozen=True, slots=True)
class ProtoBundle:
    contracts: tuple[ProtoContract, ...]
    coverage: tuple[CoverageIssue, ...]
    found: bool


def extract_protobuf(
    target: Path,
    inventory: tuple[Service, ...] | None = None,
    *,
    source_files: Mapping[str, str] | None = None,
) -> ProtoBundle:
    """Parse captured text or standalone files, retaining bounded coverage."""
    target = target.resolve()
    inventory = discover_services(target) if inventory is None else inventory
    contracts = []
    coverage = []
    found = False
    paths = (
        sorted((name for name in source_files if name.endswith(".proto")), key=Path)
        if source_files is not None
        else [path.relative_to(target).as_posix() for path in sorted(target.rglob("*.proto"))]
    )
    for name in paths:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Protobuf input must be source-relative without traversal")
        if any(p in IGNORED or p.startswith(".") for p in relative.parts):
            continue
        found = True
        service = owner(relative.as_posix(), inventory)
        if service is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    relative.as_posix(),
                    1,
                    "Protobuf file has no discovered service owner",
                )
            )
            continue
        parsed = parse_proto(
            target / relative,
            name,
            service,
            text=source_files[name] if source_files is not None else None,
        )
        coverage.extend(parsed.coverage)
        if parsed.contract is not None:
            contracts.append(parsed.contract)
    return ProtoBundle(tuple(contracts), tuple(coverage), found)


def bundle_to_dict(bundle: ProtoBundle) -> dict[str, object]:
    """Serialize only typed declaration facts, not source text."""
    from dataclasses import asdict

    return {
        "found": bundle.found,
        "contracts": [asdict(contract) for contract in bundle.contracts],
        "coverage": [issue.to_dict() for issue in bundle.coverage],
    }


def bundle_from_dict(value: object) -> ProtoBundle:
    """Validate portable declarations at the external JSON boundary."""
    from typing import Any

    def mapping(item: object) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("Invalid protobuf declaration object")
        return item

    def items(item: object) -> list[Any]:
        if not isinstance(item, list):
            raise ValueError("Invalid protobuf declaration list")
        return item

    def string(item: object) -> str:
        if not isinstance(item, str) or not item:
            raise ValueError("Invalid protobuf declaration string")
        return item

    def integer(item: object) -> int:
        if type(item) is not int or item < 1:
            raise ValueError("Invalid protobuf declaration number")
        return item

    def boolean(item: object) -> bool:
        if not isinstance(item, bool):
            raise ValueError("Invalid protobuf declaration boolean")
        return item

    data = mapping(value)
    contracts = []
    for raw in items(data["contracts"]):
        contract = mapping(raw)
        messages = []
        for raw_message in items(contract["messages"]):
            message = mapping(raw_message)
            fields = []
            for raw_field in items(message["fields"]):
                field = mapping(raw_field)
                label = string(field["label"])
                if label not in {"singular", "optional", "repeated"}:
                    raise ValueError("Invalid protobuf cardinality")
                number = integer(field["number"])
                if number > 536870911 or 19000 <= number <= 19999:
                    raise ValueError("Invalid protobuf field number")
                fields.append(
                    ProtoField(
                        string(field["name"]),
                        number,
                        string(field["type"]),
                        label,
                        integer(field["line"]),
                    )
                )
            if len({f.number for f in fields}) != len(fields) or len(
                {f.name for f in fields}
            ) != len(fields):
                raise ValueError("Duplicate protobuf fields")
            messages.append(ProtoMessage(string(message["name"]), tuple(fields)))
        services = []
        for raw_service in items(contract["services"]):
            service = mapping(raw_service)
            methods = []
            for raw_method in items(service["methods"]):
                method = mapping(raw_method)
                methods.append(
                    ProtoRpc(
                        string(method["name"]),
                        string(method["request"]),
                        string(method["response"]),
                        boolean(method["request_stream"]),
                        boolean(method["response_stream"]),
                        integer(method["line"]),
                    )
                )
            if len({m.name for m in methods}) != len(methods):
                raise ValueError("Duplicate protobuf RPCs")
            services.append(ProtoService(string(service["name"]), tuple(methods)))
        if len({m.name for m in messages}) != len(messages) or len(
            {s.name for s in services}
        ) != len(services):
            raise ValueError("Duplicate protobuf declarations")
        package = string(contract["package"])
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", package):
            raise ValueError("Invalid protobuf package")
        names = {m.name for m in messages}
        for name in [m.name for m in messages] + [s.name for s in services]:
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                raise ValueError("Invalid protobuf declaration identifier")
        for parsed_message in messages:
            for parsed_field in parsed_message.fields:
                if not re.fullmatch(r"[A-Za-z_]\w*", parsed_field.name):
                    raise ValueError("Invalid protobuf field identifier")
                if (
                    parsed_field.type not in SCALARS
                    and parsed_field.type.removeprefix(package + ".") not in names
                ):
                    raise ValueError("Unresolved protobuf field type")
        for parsed_service in services:
            for parsed_method in parsed_service.methods:
                if not re.fullmatch(r"[A-Za-z_]\w*", parsed_method.name):
                    raise ValueError("Invalid protobuf RPC identifier")
                if any(
                    kind.removeprefix(package + ".") not in names
                    for kind in (parsed_method.request, parsed_method.response)
                ):
                    raise ValueError("Unresolved protobuf RPC payload")
        contracts.append(
            ProtoContract(
                string(contract["file"]),
                string(contract["owner"]),
                package,
                tuple(messages),
                tuple(services),
            )
        )
    coverage = []
    for raw in items(data["coverage"]):
        issue = mapping(raw)
        coverage.append(
            CoverageIssue(
                CoverageReason(string(issue["reason"])),
                string(issue["file"]),
                integer(issue["line"]),
                string(issue["detail"]),
            )
        )
    found = boolean(data["found"])
    if (contracts or coverage) and not found:
        raise ValueError("Protobuf declarations contradict discovery")
    return ProtoBundle(tuple(contracts), tuple(coverage), found)
