"""Typed JavaParser facts shared by extraction and validators."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.evidence import ActivationCondition, EvidenceOrigin, EvidenceWitness
from orchestrator.core.java.serialization import SerializerKind


@dataclass(frozen=True, slots=True)
class JavaType:
    kind: str
    name: str
    element: JavaType | None = None

    def __post_init__(self) -> None:
        if (
            self.kind not in {"named", "array", "unknown"}
            or not isinstance(self.name, str)
            or not self.name
            or (self.kind == "array") != isinstance(self.element, JavaType)
        ):
            raise ValueError("Invalid Java wire type")

    @classmethod
    def parse(cls, value: Any, depth: int = 0) -> JavaType:
        if depth > 64 or not isinstance(value, dict) or set(value) != {"kind", "name", "element"}:
            raise ValueError("Malformed Java wire type")
        return cls(
            value["kind"],
            value["name"],
            cls.parse(value["element"], depth + 1) if value["element"] is not None else None,
        )


def wire_type(name: str, depth: int = 0) -> JavaType:
    """Normalize only resolved concrete names and supported array/List/Set spellings."""
    name = name.strip()
    if depth >= 64 or name.startswith("?") or not name:
        return JavaType("unknown", name or "unresolved")
    if name.endswith("[]"):
        return JavaType("array", name, wire_type(name[:-2], depth + 1))
    collection = re.fullmatch(r"java\.util\.(?:List|Set)<(.+)>", name)
    if collection:
        nesting = 0
        for character in collection[1]:
            if character == "," and nesting == 0:
                break
            nesting += (character == "<") - (character == ">")
            if nesting < 0:
                break
        else:
            if nesting == 0:
                return JavaType("array", name, wire_type(collection[1], depth + 1))
    if not re.fullmatch(r"[\w.$]+", name) or name in {"java.util.List", "java.util.Set"}:
        return JavaType("unknown", name)
    return JavaType("named", name)


def shape_agrees(actual: JavaType, expected: JavaType) -> bool:
    if actual.name != expected.name:
        return False
    if actual.kind == "unknown":
        return True
    if actual.kind != expected.kind:
        return False
    return actual.element is None or (
        expected.element is not None and shape_agrees(actual.element, expected.element)
    )


@dataclass(frozen=True, slots=True)
class JavaField:
    name: str
    type: str
    line: int
    wire_name: str = ""
    serialize: bool | None = True
    deserialize: bool | None = True
    jackson: bool = False
    shape: JavaType | None = None
    limits: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    omit_null: bool | None = False
    rejects_null: bool | None = False
    required_on_input: bool | None = False

    @property
    def property_name(self) -> str:
        return self.wire_name or self.name

    @classmethod
    def parse(cls, value: Any) -> JavaField:
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "name",
                "type",
                "line",
                "wire_name",
                "serialize",
                "deserialize",
                "jackson",
                "shape",
                "limits",
                "aliases",
                "omit_null",
                "rejects_null",
                "required_on_input",
            }
            or not all(
                isinstance(value[k], str) and value[k] for k in ("name", "type", "wire_name")
            )
            or type(value["line"]) is not int
            or value["line"] < 1
            or any(
                value[k] is not None and type(value[k]) is not bool
                for k in (
                    "serialize",
                    "deserialize",
                    "omit_null",
                    "rejects_null",
                    "required_on_input",
                )
            )
            or type(value["jackson"]) is not bool
            or not isinstance(value["limits"], list)
            or not all(isinstance(v, str) and v for v in value["limits"])
            or not isinstance(value["aliases"], list)
            or not all(isinstance(v, str) and v for v in value["aliases"])
            or len(set(value["aliases"])) != len(value["aliases"])
            or value["aliases"]
            and not value["jackson"]
        ):
            raise ValueError("Malformed Java wire field")
        shape = JavaType.parse(value["shape"])
        if (
            not shape_agrees(shape, wire_type(value["type"]))
            or (
                not value["jackson"]
                and not value["limits"]
                and (
                    value["wire_name"] != value["name"]
                    or value["serialize"] is not True
                    or value["deserialize"] is not True
                    or any(
                        value[key] is not False
                        for key in ("omit_null", "rejects_null", "required_on_input")
                    )
                )
            )
            or (
                not value["limits"] and (value["serialize"] is None or value["deserialize"] is None)
            )
        ):
            raise ValueError("Wire field metadata disagrees with its type/annotation evidence")
        return cls(
            **{
                **value,
                "shape": shape,
                "limits": tuple(value["limits"]),
                "aliases": tuple(value["aliases"]),
            }
        )


@dataclass(frozen=True, slots=True)
class JavaDto:
    service: str
    file: str
    line: int
    name: str
    fields: tuple[JavaField, ...]
    limits: tuple[str, ...] = ()
    serializer: SerializerKind = SerializerKind.UNKNOWN
    serializer_evidence: tuple[str, ...] = ()
    ignores_unknown: bool | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.serializer, SerializerKind)
            or not all(isinstance(v, str) and v for v in self.serializer_evidence)
            or not all(isinstance(v, str) and v for v in self.limits)
            or self.ignores_unknown is not None
            and type(self.ignores_unknown) is not bool
        ):
            raise ValueError("Invalid DTO serialization evidence")


class JavaResponseKind(StrEnum):
    DECLARATION = "declaration"
    CALL = "call"


@dataclass(frozen=True, slots=True)
class JavaResponse:
    file: str
    first: int
    last: int
    type: str
    kind: JavaResponseKind
    column: int = 0
    media: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class JavaRequest:
    file: str
    first: int
    last: int
    kind: JavaResponseKind
    type: str | None
    present: bool | None
    media: tuple[str, ...] | None
    column: int = 0


@dataclass(frozen=True, slots=True)
class JavaRepositoryCall:
    line: int
    column: int
    name: str

    @classmethod
    def parse(cls, value: Any) -> JavaRepositoryCall:
        if (
            not isinstance(value, dict)
            or set(value) != {"line", "column", "name"}
            or any(type(value[k]) is not int or value[k] < 1 for k in ("line", "column"))
            or not isinstance(value["name"], str)
            or not value["name"]
        ):
            raise ValueError("Invalid direct repository call witness")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class JavaRepositoryField:
    name: str
    type: str
    line: int
    calls: tuple[JavaRepositoryCall, ...]

    @classmethod
    def parse(cls, value: Any) -> JavaRepositoryField:
        if (
            not isinstance(value, dict)
            or set(value) != {"name", "type", "line", "calls"}
            or any(not isinstance(value[k], str) or not value[k] for k in ("name", "type"))
            or value["type"].startswith("?")
            or type(value["line"]) is not int
            or value["line"] < 1
            or not isinstance(value["calls"], list)
        ):
            raise ValueError("Invalid qualified repository field witness")
        calls = tuple(JavaRepositoryCall.parse(call) for call in value["calls"])
        if len(set(calls)) != len(calls):
            raise ValueError("Duplicate direct repository call witness")
        return cls(value["name"], value["type"], value["line"], calls)


@dataclass(frozen=True, slots=True)
class JavaController:
    service: str
    file: str
    line: int
    name: str
    fields: tuple[str, ...]
    repositories: tuple[JavaRepositoryField, ...] = ()


@dataclass(frozen=True, slots=True)
class JavaEndpoint:
    service: str
    file: str
    line: int
    paths: tuple[str, ...]
    versioned: bool
    uncertain: bool
    methods: tuple[str, ...] | None = None
    response_type: str | None = None
    response_media: tuple[str, ...] | None = None
    origin: EvidenceOrigin = EvidenceOrigin.DIRECT_SOURCE
    witnesses: tuple[EvidenceWitness, ...] = ()
    conditions: tuple[ActivationCondition, ...] = ()
    declared_media: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.origin, EvidenceOrigin)
            or not isinstance(self.witnesses, tuple)
            or not all(isinstance(witness, EvidenceWitness) for witness in self.witnesses)
            or not isinstance(self.conditions, tuple)
            or any(
                not isinstance(condition, ActivationCondition)
                or condition.application != self.service
                for condition in self.conditions
            )
        ):
            raise ValueError("Invalid provider derivation provenance")
        if self.origin is not EvidenceOrigin.DIRECT_SOURCE and not self.witnesses:
            raise ValueError("Derived provider requires source witnesses")
        allowed = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
        if (
            not isinstance(self.service, str)
            or not self.service
            or not isinstance(self.file, str)
            or not self.file
            or type(self.line) is not int
            or self.line < 1
            or not isinstance(self.paths, tuple)
            or not all(isinstance(p, str) for p in self.paths)
            or type(self.versioned) is not bool
            or type(self.uncertain) is not bool
        ):
            raise ValueError("Invalid provider endpoint provenance")
        if self.methods is not None and (
            not isinstance(self.methods, tuple)
            or not self.methods
            or not all(isinstance(v, str) and v in allowed for v in self.methods)
            or len(set(self.methods)) != len(self.methods)
        ):
            raise ValueError("Invalid qualified provider methods")
        if self.response_type is not None and (
            not isinstance(self.response_type, str) or not self.response_type
        ):
            raise ValueError("Invalid provider response declaration")
        for media in (self.response_media, self.declared_media):
            if media is not None and (
                not isinstance(media, tuple)
                or not media
                or not all(isinstance(v, str) and v for v in media)
                or len(set(media)) != len(media)
            ):
                raise ValueError("Invalid provider response media")

    @classmethod
    def parse(cls, value: Any) -> JavaEndpoint:
        keys = {
            "service",
            "file",
            "line",
            "paths",
            "versioned",
            "uncertain",
            "methods",
            "response_type",
            "response_media",
            "declared_media",
            "origin",
            "witnesses",
            "conditions",
        }
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError("Malformed provider endpoint")
        optional_lists = ("methods", "response_media", "declared_media")
        for key in ("paths", "witnesses", "conditions", *optional_lists):
            if value[key] is None and key in optional_lists:
                continue
            if not isinstance(value[key], list):
                raise ValueError("Malformed provider endpoint lists")
        return cls(
            **{
                **value,
                "paths": tuple(value["paths"]),
                "origin": EvidenceOrigin(value["origin"]),
                "witnesses": tuple(EvidenceWitness.parse(item) for item in value["witnesses"]),
                "conditions": tuple(
                    ActivationCondition.parse(item) for item in value["conditions"]
                ),
                **{
                    key: tuple(value[key]) if value[key] is not None else None
                    for key in optional_lists
                },
            }
        )


@dataclass(frozen=True, slots=True)
class JavaLoopCall:
    service: str
    file: str
    line: int
    name: str
    column: int


@dataclass(frozen=True, slots=True)
class JavaMessage:
    service: str
    file: str
    line: int
    framework: str
    role: str
    names: tuple[str, ...] | None
    limits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class JavaPayload:
    service: str
    file: str
    line: int
    parameter: str
    type: str
    validated: bool
    json: bool | None


class HttpReceiverKind(StrEnum):
    WEBCLIENT = "webclient"
    RESTCLIENT = "restclient"
    HTTP_SERVICE = "http_service"
    SUPPORTED = "supported"
    OTHER = "other"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class JavaHttpDestination:
    value: str
    kind: str
    path_known: bool
    line: int


@dataclass(frozen=True, slots=True)
class JavaHttpServiceRoute:
    group: str | None
    route: str | None


@dataclass(frozen=True, slots=True)
class JavaHttpCall:
    file: str
    line: int
    column: int
    name: str
    receiver: HttpReceiverKind
    arguments: tuple[str, ...]
    destination: str | None = None
    method: str | None = None
    destinations: tuple[JavaHttpDestination, ...] = ()
    default_uri_handler: bool = False
    service_route: JavaHttpServiceRoute | None = None


class JavaGrpcKind(StrEnum):
    CHANNEL = "channel"
    STUB = "stub"
    RPC = "rpc"


@dataclass(frozen=True, slots=True)
class JavaGrpcCall:
    file: str
    line: int
    column: int
    name: str
    kind: JavaGrpcKind
    service_type: str
    deadline_line: int | None


class JavaGrpcRole(StrEnum):
    CLIENT = "client"
    PROVIDER = "provider"


@dataclass(frozen=True, slots=True)
class JavaGrpcBinding:
    file: str
    line: int
    column: int
    name: str
    role: JavaGrpcRole
    service_type: str | None
    client_name: str | None
    calls: tuple[JavaGrpcCall, ...] = ()
    limits: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JavaAnnotation:
    name: str
    arguments: str
    qualified_name: str = ""
    line: int = 0
    end_line: int = 0


@dataclass(frozen=True, slots=True)
class JavaClientMethod:
    file: str
    first: int
    last: int
    column: int
    name: str
    annotations: tuple[JavaAnnotation, ...]
    parameters: str
    return_type: str


@dataclass(frozen=True, slots=True)
class JavaClient:
    file: str
    line: int
    annotations: tuple[JavaAnnotation, ...]
    methods: tuple[JavaClientMethod, ...]
    qualified_name: str = ""
    inherited: bool = False


@dataclass(frozen=True, slots=True)
class JavaSourceMethod:
    file: str
    line: int
    declaring_type: str
    name: str
    parameter_count: int
    signature: str | None
    end_line: int = 0
    # Resolved source callees ("declaring.Type#name/parameterCount"), one per call site, and
    # declaring-type ancestors.
    calls: tuple[str, ...] = ()
    supertypes: tuple[str, ...] = ()
    loop_calls: tuple[str, ...] = ()  # the call sites of calls that sit inside a loop
    statements: int = 0  # non-block statements in the body: the in-service work proxy
    model_attribute: bool = False  # Spring MVC runs it before each handler of its controller

    @property
    def key(self) -> str:
        return f"{self.declaring_type}#{self.name}/{self.parameter_count}"

    @classmethod
    def parse(cls, value: Any) -> JavaSourceMethod:
        keys = {"file", "line", "declaring_type", "name", "parameter_count", "signature"}
        flow = {"end_line", "calls", "supertypes", "loop_calls", "statements"}
        if (
            not isinstance(value, dict)
            or set(value) - {"model_attribute"} != keys | flow
            or type(value.get("model_attribute", False)) is not bool
            or any(
                not isinstance(value[k], str) or not value[k]
                for k in ("file", "declaring_type", "name")
            )
            or type(value["line"]) is not int
            or value["line"] < 1
            or type(value["end_line"]) is not int
            or value["end_line"] < value["line"]
            or type(value["parameter_count"]) is not int
            or value["parameter_count"] < 0
            or value["signature"] is not None
            and not isinstance(value["signature"], str)
            or any(
                not isinstance(value[k], list)
                or not all(isinstance(v, str) and v for v in value[k])
                for k in ("calls", "supertypes", "loop_calls")
            )
            or Counter(value["loop_calls"]) - Counter(value["calls"])
            or type(value["statements"]) is not int
            or value["statements"] < 0
        ):
            raise ValueError("Invalid Java source method witness")
        return cls(
            **{k: value[k] for k in keys},
            end_line=value["end_line"],
            calls=tuple(value["calls"]),
            supertypes=tuple(value["supertypes"]),
            loop_calls=tuple(value["loop_calls"]),
            statements=value["statements"],
            model_attribute=value.get("model_attribute", False),
        )


@dataclass(frozen=True, slots=True)
class JavaDataAccess:
    service: str
    file: str
    line: int
    column: int
    kind: str  # repository, panache, jdbc, mongo or jpa
    receiver: str


@dataclass(frozen=True, slots=True)
class JavaExternalImplementation:
    """A source class implementing interfaces absent from source, with its method names/lines."""

    service: str
    file: str
    line: int
    type: str
    interfaces: tuple[str, ...]
    methods: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class JavaEnergyMessage:
    """Energy-only: a message send or a receiving handler; names are topics or channels."""

    service: str
    file: str
    line: int
    column: int
    role: str  # send | receive
    kind: str  # kafka | smallrye
    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class JavaEnergyRpc:
    """Energy-only: a gRPC client call site, or a provider class with its methods."""

    service: str
    file: str
    line: int
    column: int
    role: str  # client | provider
    rpc_service: str
    method: str
    methods: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class JavaSourceSize:
    file: str
    code_lines: int | None
    status: str


@dataclass(frozen=True, slots=True)
class JavaFacts:
    dtos: tuple[JavaDto, ...] = ()
    responses: tuple[JavaResponse, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()
    controllers: tuple[JavaController, ...] = ()
    endpoints: tuple[JavaEndpoint, ...] = ()
    loops: tuple[JavaLoopCall, ...] = ()
    messages: tuple[JavaMessage, ...] = ()
    payloads: tuple[JavaPayload, ...] = ()
    requests: tuple[JavaRequest, ...] = ()
    http_calls: tuple[JavaHttpCall, ...] = ()
    client_methods: tuple[JavaClientMethod, ...] = ()
    clients: tuple[JavaClient, ...] = ()
    customizations: tuple[CoverageIssue, ...] = ()
    source_methods: tuple[JavaSourceMethod, ...] = ()
    grpc_calls: tuple[JavaGrpcCall, ...] = ()
    source_sizes: tuple[JavaSourceSize, ...] = ()
    grpc_bindings: tuple[JavaGrpcBinding, ...] = ()
    data_access: tuple[JavaDataAccess, ...] = ()
    # Spring MVC view handlers; only the energy profile uses them, never contract checks.
    view_endpoints: tuple[JavaEndpoint, ...] = ()
    external_implementations: tuple[JavaExternalImplementation, ...] = ()
    # Calls run per element by an iterating lambda; energy-only, never chatty-call candidates.
    iterations: tuple[JavaLoopCall, ...] = ()
    energy_messages: tuple[JavaEnergyMessage, ...] = ()
    energy_rpc: tuple[JavaEnergyRpc, ...] = ()
