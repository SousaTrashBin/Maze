"""Validate and decode the JavaParser JSON protocol without launching tooling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaAnnotation,
    JavaClient,
    JavaClientMethod,
    JavaController,
    JavaDataAccess,
    JavaDto,
    JavaEndpoint,
    JavaEnergyMessage,
    JavaEnergyRpc,
    JavaExternalImplementation,
    JavaFacts,
    JavaField,
    JavaGrpcBinding,
    JavaGrpcCall,
    JavaGrpcKind,
    JavaGrpcRole,
    JavaHttpCall,
    JavaHttpDestination,
    JavaHttpServiceRoute,
    JavaLoopCall,
    JavaMessage,
    JavaPayload,
    JavaRepositoryField,
    JavaRequest,
    JavaResponse,
    JavaResponseKind,
    JavaSourceMethod,
    JavaSourceSize,
)
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.tooling.errors import ScanError


def _decode_annotations(rows: Any) -> tuple[JavaAnnotation, ...]:
    if not isinstance(rows, list) or not all(
        isinstance(a, dict)
        and isinstance(a.get("name"), str)
        and isinstance(a.get("arguments"), str)
        for a in rows
    ):
        raise ScanError("JavaParser returned invalid annotation facts")
    if not all(
        isinstance(a.get("qualified_name"), str)
        and type(a.get("line")) is int
        and a["line"] > 0
        and type(a.get("end_line")) is int
        and a["end_line"] >= a["line"]
        for a in rows
    ):
        raise ScanError("JavaParser returned invalid annotation provenance")
    return tuple(
        JavaAnnotation(a["name"], a["arguments"], a["qualified_name"], a["line"], a["end_line"])
        for a in rows
    )


def _decode_source_methods(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaSourceMethod, ...]:
    source_methods: list[JavaSourceMethod] = []
    if not isinstance(data.get("source_methods"), list):
        raise ScanError("JavaParser returned invalid source method witnesses")
    for row in data["source_methods"]:
        method = JavaSourceMethod.parse(row)
        path = (directory / method.file).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("Java source method witness escapes source")
        relative = path.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            from dataclasses import replace

            source_methods.append(replace(method, file=relative))
    return tuple(source_methods)


_DATA_ACCESS_KINDS = frozenset({"repository", "panache", "jdbc", "mongo", "jpa"})


def _decode_data_access(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaDataAccess, ...]:
    rows = data.get("data_access")
    if not isinstance(rows, list):
        raise ScanError("JavaParser returned invalid data-access facts")
    accesses = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"file", "line", "column", "kind", "receiver"}
            or not isinstance(row["file"], str)
            or any(type(row[k]) is not int or row[k] < 1 for k in ("line", "column"))
            or row["kind"] not in _DATA_ACCESS_KINDS
            or not isinstance(row["receiver"], str)
            or not row["receiver"]
        ):
            raise ScanError("JavaParser returned invalid data-access facts")
        path = (directory / row["file"]).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("Java data-access witness escapes source")
        relative = path.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            accesses.append(
                JavaDataAccess(
                    service.name, relative, row["line"], row["column"], row["kind"], row["receiver"]
                )
            )
    return tuple(accesses)


def _decode_external_implementations(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaExternalImplementation, ...]:
    rows = data.get("external_implementations", [])
    if not isinstance(rows, list):
        raise ScanError("JavaParser returned invalid external implementation facts")
    found = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"file", "line", "type", "interfaces", "methods"}
            or not isinstance(row["file"], str)
            or type(row["line"]) is not int
            or not isinstance(row["type"], str)
            or not isinstance(row["interfaces"], list)
            or not all(isinstance(i, str) and i for i in row["interfaces"])
            or not isinstance(row["methods"], list)
            or not all(
                isinstance(m, dict)
                and set(m) == {"name", "line"}
                and isinstance(m["name"], str)
                and type(m["line"]) is int
                for m in row["methods"]
            )
        ):
            raise ScanError("JavaParser returned invalid external implementation facts")
        path = (directory / row["file"]).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("Java external implementation escapes source")
        relative = path.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            found.append(
                JavaExternalImplementation(
                    service.name,
                    relative,
                    row["line"],
                    row["type"],
                    tuple(row["interfaces"]),
                    tuple((m["name"], m["line"]) for m in row["methods"]),
                )
            )
    return tuple(found)


def _decode_energy_remote(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[tuple[JavaEnergyMessage, ...], tuple[JavaEnergyRpc, ...]]:
    messages, rpc = [], []
    for key in ("energy_messages", "energy_rpc"):
        rows = data.get(key, [])
        if not isinstance(rows, list):
            raise ScanError("JavaParser returned invalid energy remote facts")
        for row in rows:
            base = {"file", "line", "column", "role"}
            valid = (
                isinstance(row, dict)
                and base <= set(row)
                and isinstance(row["file"], str)
                and all(type(row[k]) is int and row[k] >= 1 for k in ("line", "column"))
            )
            if valid and key == "energy_messages":
                valid = (
                    set(row) == base | {"kind", "names"}
                    and row["role"] in {"send", "receive"}
                    and row["kind"] in {"kafka", "smallrye"}
                    and isinstance(row["names"], list)
                    and all(isinstance(n, str) and n for n in row["names"])
                )
            elif valid:
                valid = (
                    set(row) == base | {"service", "method", "methods"}
                    and row["role"] in {"client", "provider"}
                    and isinstance(row["service"], str)
                    and bool(row["service"])
                    and isinstance(row["method"], str)
                    and isinstance(row["methods"], list)
                    and all(
                        isinstance(m, dict)
                        and set(m) == {"name", "line"}
                        and isinstance(m["name"], str)
                        and type(m["line"]) is int
                        for m in row["methods"]
                    )
                )
            if not valid:
                raise ScanError("JavaParser returned invalid energy remote facts")
            path = (directory / row["file"]).resolve()
            if not path.is_relative_to(target) or not path.is_file():
                raise ScanError("Java energy remote fact escapes source")
            relative = path.relative_to(target).as_posix()
            if owner(relative, services) != service.name:
                continue
            if key == "energy_messages":
                messages.append(
                    JavaEnergyMessage(
                        service.name,
                        relative,
                        row["line"],
                        row["column"],
                        row["role"],
                        row["kind"],
                        tuple(row["names"]),
                    )
                )
            else:
                rpc.append(
                    JavaEnergyRpc(
                        service.name,
                        relative,
                        row["line"],
                        row["column"],
                        row["role"],
                        row["service"],
                        row["method"],
                        tuple((m["name"], m["line"]) for m in row["methods"]),
                    )
                )
    return tuple(messages), tuple(rpc)


def _decode_http_calls(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaHttpCall, ...]:
    http_calls: list[JavaHttpCall] = []
    if not isinstance(data.get("http_calls"), list):
        raise ScanError("JavaParser returned invalid HTTP receiver facts")
    for row in data["http_calls"]:
        if not isinstance(row, dict):
            raise ScanError("JavaParser returned invalid HTTP receiver provenance")
        service_route = row.get("service_route")
        is_service = row.get("receiver") == HttpReceiverKind.HTTP_SERVICE.value
        if (
            is_service
            and (
                not isinstance(service_route, dict)
                or set(service_route) != {"group", "route"}
                or any(
                    value is not None and not isinstance(value, str)
                    for value in service_route.values()
                )
            )
            or not is_service
            and service_route is not None
        ):
            raise ScanError("JavaParser returned invalid HTTP Service route")
        if (
            not isinstance(row.get("file"), str)
            or type(row.get("line")) is not int
            or row["line"] < 1
            or type(row.get("column")) is not int
            or row["column"] < 1
            or not isinstance(row.get("name"), str)
            or not isinstance(row.get("arguments"), list)
            or not all(isinstance(a, str) for a in row["arguments"])
            or row.get("receiver") not in {kind.value for kind in HttpReceiverKind}
            or type(row.get("default_uri_handler")) is not bool
            or row.get("default_uri_handler")
            and row.get("receiver") != HttpReceiverKind.SUPPORTED.value
            or row.get("receiver") == HttpReceiverKind.WEBCLIENT.value
            and row.get("name") not in {"retrieve", "exchangeToMono", "exchangeToFlux"}
            or row.get("receiver") == HttpReceiverKind.RESTCLIENT.value
            and row.get("name") not in {"retrieve", "exchange"}
            or (row.get("destination") is not None and not isinstance(row["destination"], str))
            or "method" not in row
            or row["method"] is not None
            and (
                not isinstance(row["method"], str)
                or (
                    row["method"] not in {"GET", "POST", "PUT", "PATCH", "DELETE"}
                    if row["receiver"]
                    in {HttpReceiverKind.WEBCLIENT.value, HttpReceiverKind.RESTCLIENT.value}
                    else row["method"]
                    not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
                    or not is_service
                    and (
                        row["name"] != "exchange"
                        or row["receiver"] != HttpReceiverKind.SUPPORTED.value
                    )
                )
            )
        ):
            raise ScanError("JavaParser returned invalid HTTP receiver provenance")
        file = (directory / row["file"]).resolve()
        if not file.is_relative_to(target) or not file.is_file():
            raise ScanError("JavaParser HTTP receiver file escapes source")
        alternatives = row.get("destinations")
        if (
            not isinstance(alternatives, list)
            or len(alternatives) > 8
            or any(
                not isinstance(d, dict)
                or not isinstance(d.get("value"), str)
                or d.get("kind") not in {"proven", "initializer_candidate"}
                or type(d.get("path_known")) is not bool
                or type(d.get("line")) is not int
                or d["line"] < 1
                for d in alternatives
            )
        ):
            raise ScanError("JavaParser returned invalid HTTP destination alternatives")
        relative = file.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            http_calls.append(
                JavaHttpCall(
                    relative,
                    row["line"],
                    row["column"],
                    row["name"],
                    HttpReceiverKind(row["receiver"]),
                    tuple(row["arguments"]),
                    row.get("destination"),
                    row["method"],
                    tuple(
                        JavaHttpDestination(d["value"], d["kind"], d["path_known"], d["line"])
                        for d in alternatives
                    ),
                    row["default_uri_handler"],
                    JavaHttpServiceRoute(service_route["group"], service_route["route"])
                    if service_route is not None
                    else None,
                )
            )

    return tuple(http_calls)


def _decode_grpc_calls(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
    *,
    bound_type: str | None = None,
) -> tuple[JavaGrpcCall, ...]:
    import re

    rows = data.get("grpc_calls")
    if not isinstance(rows, list):
        raise ScanError("JavaParser returned invalid gRPC facts")
    facts = []
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row)
            != {"file", "line", "column", "name", "kind", "service_type", "deadline_line"}
            or not isinstance(row["file"], str)
            or Path(row["file"]).is_absolute()
            or ".." in Path(row["file"]).parts
            or any(type(row[k]) is not int or row[k] < 1 for k in ("line", "column"))
            or not isinstance(row["kind"], str)
            or row["kind"] not in {"channel", "stub", "rpc"}
            or any(
                not isinstance(row[k], str)
                or not re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", row[k])
                for k in ("name", "service_type")
            )
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", row["name"])
            or row["kind"] == "channel"
            and (
                row["service_type"] != "io.grpc.ManagedChannelBuilder"
                or row["name"] not in {"forAddress", "forTarget"}
            )
            or row["kind"] != "channel"
            and bound_type is None
            and not row["service_type"].endswith("Grpc")
            or bound_type is not None
            and (
                row["kind"] != "rpc"
                or row["service_type"] != bound_type
                or row["deadline_line"] is not None
            )
            or row["kind"] == "stub"
            and row["name"] not in {"newStub", "newBlockingStub", "newFutureStub"}
            or row["deadline_line"] is not None
            and (
                type(row["deadline_line"]) is not int
                or not 1 <= row["deadline_line"] <= row["line"]
                or row["kind"] != "rpc"
            )
        ):
            raise ScanError("JavaParser returned invalid gRPC provenance")
        path = (directory / row["file"]).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("JavaParser gRPC witness escapes source")
        # JavaParser counts physical lines and UTF-16 code units, including inside literals.
        lines = path.read_text(encoding="utf-8").split("\n")
        line = lines[row["line"] - 1] if row["line"] <= len(lines) else ""
        tail = line.encode("utf-16-le")[2 * (row["column"] - 1) :].decode(
            "utf-16-le", errors="replace"
        )
        if not re.match(re.escape(row["name"]) + r"(?![\w$])", tail):
            raise ScanError("JavaParser gRPC witness disagrees with source")
        relative = path.relative_to(target).as_posix()
        identity = (relative, row["line"], row["column"])
        if identity in seen:
            raise ScanError("Duplicate JavaParser gRPC witness")
        seen.add(identity)
        if owner(relative, services) == service.name:
            facts.append(
                JavaGrpcCall(**(row | {"file": relative, "kind": JavaGrpcKind(row["kind"])}))
            )
    return tuple(facts)


def _decode_grpc_bindings(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaGrpcBinding, ...]:
    import re

    rows = data.get("grpc_bindings")
    if not isinstance(rows, list):
        raise ScanError("JavaParser returned invalid gRPC binding facts")
    facts = []
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row)
            != {
                "file",
                "line",
                "column",
                "name",
                "role",
                "service_type",
                "client_name",
                "calls",
                "limits",
            }
            or not isinstance(row["file"], str)
            or Path(row["file"]).is_absolute()
            or ".." in Path(row["file"]).parts
            or not row["file"].endswith(".java")
            or any(type(row[k]) is not int or row[k] < 1 for k in ("line", "column"))
            or not isinstance(row["name"], str)
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", row["name"])
            or not isinstance(row["role"], str)
            or row["role"] not in {"client", "provider"}
            or row["service_type"] is not None
            and (
                not isinstance(row["service_type"], str)
                or not re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", row["service_type"])
            )
            or row["client_name"] is not None
            and (
                not isinstance(row["client_name"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", row["client_name"])
            )
            or row["role"] == "provider"
            and (row["client_name"] is not None or row["calls"] != [])
            or row["service_type"] is None
            and row["calls"] != []
            or not isinstance(row["limits"], list)
            or any(not isinstance(limit, str) or not limit for limit in row["limits"])
        ):
            raise ScanError("JavaParser returned invalid gRPC binding provenance")
        path = (directory / row["file"]).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("JavaParser gRPC binding escapes source")
        lines = path.read_text(encoding="utf-8").split("\n")
        line = lines[row["line"] - 1] if row["line"] <= len(lines) else ""
        tail = line.encode("utf-16-le")[2 * (row["column"] - 1) :].decode(
            "utf-16-le", errors="replace"
        )
        if not re.match(re.escape(row["name"]) + r"(?![\w$])", tail):
            raise ScanError("JavaParser gRPC binding disagrees with source")
        calls = _decode_grpc_calls(
            {"grpc_calls": row["calls"]},
            target,
            directory,
            service,
            services,
            bound_type=row["service_type"],
        )
        if any(call.file != path.relative_to(target).as_posix() for call in calls):
            raise ScanError("JavaParser gRPC call disagrees with binding source")
        relative = path.relative_to(target).as_posix()
        identity = (relative, row["line"], row["column"])
        if identity in seen:
            raise ScanError("Duplicate JavaParser gRPC binding")
        seen.add(identity)
        if owner(relative, services) == service.name:
            facts.append(
                JavaGrpcBinding(
                    relative,
                    row["line"],
                    row["column"],
                    row["name"],
                    JavaGrpcRole(row["role"]),
                    row["service_type"],
                    row["client_name"],
                    calls,
                    tuple(row["limits"]),
                )
            )
    return tuple(facts)


def _decode_capabilities(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[
    tuple[JavaClient, ...],
    tuple[JavaClientMethod, ...],
    tuple[CoverageIssue, ...],
    tuple[CoverageIssue, ...],
]:
    clients: list[JavaClient] = []
    client_methods: list[JavaClientMethod] = []
    coverage: list[CoverageIssue] = []
    customizations: list[CoverageIssue] = []
    for key in ("clients", "coverage", "customizations"):
        if not isinstance(data.get(key), list):
            raise ScanError("JavaParser returned invalid capability facts")
        for row in data[key]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("file"), str)
                or type(row.get("line")) is not int
                or row["line"] < 1
            ):
                raise ScanError("JavaParser returned invalid capability provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser capability file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) != service.name:
                continue
            if key != "clients":
                if not isinstance(row.get("detail"), str):
                    raise ScanError("JavaParser returned invalid capability gap")
                (coverage if key == "coverage" else customizations).append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED_SOURCE, relative, row["line"], row["detail"]
                    )
                )
            else:
                if (
                    not isinstance(row.get("qualified_name"), str)
                    or type(row.get("inherited")) is not bool
                ):
                    raise ScanError("JavaParser returned invalid client identity")
                methods = []
                if not isinstance(row.get("methods"), list):
                    raise ScanError("JavaParser returned invalid client methods")
                for method in row["methods"]:
                    if (
                        not isinstance(method, dict)
                        or type(method.get("first")) is not int
                        or method["first"] < 1
                        or type(method.get("last")) is not int
                        or method["last"] < method["first"]
                        or type(method.get("column")) is not int
                        or method["column"] < 1
                        or not all(
                            isinstance(method.get(k), str)
                            for k in ("file", "name", "parameters", "return_type")
                        )
                    ):
                        raise ScanError("JavaParser returned invalid client method identity")
                    method_file = (directory / method["file"]).resolve()
                    if not method_file.is_relative_to(target) or not method_file.is_file():
                        raise ScanError("JavaParser client method file escapes source")
                    method_relative = method_file.relative_to(target).as_posix()
                    if owner(method_relative, services) != service.name:
                        coverage.append(
                            CoverageIssue(
                                CoverageReason.UNSUPPORTED_SOURCE,
                                relative,
                                row["line"],
                                "Inherited client method is outside its service-owned source inputs; its contract remains unknown.",
                            )
                        )
                        continue
                    methods.append(
                        JavaClientMethod(
                            method_relative,
                            method["first"],
                            method["last"],
                            method["column"],
                            method["name"],
                            _decode_annotations(method.get("annotations")),
                            method["parameters"],
                            method["return_type"],
                        )
                    )
                client_methods.extend(methods)
                clients.append(
                    JavaClient(
                        relative,
                        row["line"],
                        _decode_annotations(row.get("annotations")),
                        tuple(methods),
                        row["qualified_name"],
                        row["inherited"],
                    )
                )
    return tuple(clients), tuple(client_methods), tuple(coverage), tuple(customizations)


def _decode_structure(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
    serializer: SerializerKind,
) -> tuple[
    tuple[JavaController, ...],
    tuple[JavaEndpoint, ...],
    tuple[JavaLoopCall, ...],
    tuple[JavaPayload, ...],
    tuple[JavaEndpoint, ...],
    tuple[JavaLoopCall, ...],
]:
    controllers: list[JavaController] = []
    endpoints: list[JavaEndpoint] = []
    views: list[JavaEndpoint] = []
    iterations: list[JavaLoopCall] = []
    data = {
        **data,
        "view_endpoints": data.get("view_endpoints", []),
        "iterations": data.get("iterations", []),
    }
    loops: list[JavaLoopCall] = []
    payloads: list[JavaPayload] = []
    for key in ("controllers", "endpoints", "view_endpoints", "loops", "iterations", "payloads"):
        if not isinstance(data.get(key), list):
            raise ScanError("JavaParser returned invalid structural facts")
        for row in data[key]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("file"), str)
                or type(row.get("line")) is not int
                or row["line"] < 1
            ):
                raise ScanError("JavaParser returned invalid structural provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser structural file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) != service.name:
                continue
            if key == "controllers":
                if (
                    not isinstance(row.get("fields"), list)
                    or not all(isinstance(f, str) for f in row["fields"])
                    or not isinstance(row.get("name"), str)
                    or not isinstance(row.get("repositories"), list)
                ):
                    raise ScanError("JavaParser returned invalid controller")
                try:
                    repositories = tuple(JavaRepositoryField.parse(r) for r in row["repositories"])
                    if len({r.name for r in repositories}) != len(repositories):
                        raise ValueError("Duplicate repository field")
                except (ValueError, TypeError) as error:
                    raise ScanError(
                        "JavaParser returned invalid controller repository witnesses"
                    ) from error
                controllers.append(
                    JavaController(
                        service.name,
                        relative,
                        row["line"],
                        row["name"],
                        tuple(row["fields"]),
                        repositories,
                    )
                )
            elif key in ("endpoints", "view_endpoints"):
                try:
                    from orchestrator.core.evidence import EvidenceWitness

                    witnesses = []
                    for item in row.get("witnesses", ()):
                        witness = EvidenceWitness.parse(item)
                        location = (directory / witness.file).resolve()
                        if (
                            not location.is_relative_to(target)
                            or not location.is_file()
                            or owner(location.relative_to(target).as_posix(), services)
                            != service.name
                            or witness.line > len(location.read_text().splitlines())
                        ):
                            raise ValueError("Provider witness escapes source")
                        witnesses.append(
                            {
                                "file": location.relative_to(target).as_posix(),
                                "line": witness.line,
                                "reason": witness.reason,
                            }
                        )
                    endpoint = JavaEndpoint.parse(
                        {
                            **row,
                            "file": relative,
                            "service": service.name,
                            "witnesses": witnesses,
                            "conditions": [
                                {**condition, "application": service.name}
                                for condition in row.get("conditions", ())
                            ],
                        }
                    )
                    if serializer is not SerializerKind.JACKSON:
                        from dataclasses import replace

                        endpoint = replace(endpoint, response_type=None, response_media=None)
                    (endpoints if key == "endpoints" else views).append(endpoint)
                except (TypeError, ValueError) as exc:
                    raise ScanError("JavaParser returned invalid endpoint") from exc
            elif key in ("loops", "iterations"):
                if (
                    not isinstance(row.get("name"), str)
                    or type(row.get("column")) is not int
                    or row["column"] < 1
                ):
                    raise ScanError("JavaParser returned invalid loop call")
                (loops if key == "loops" else iterations).append(
                    JavaLoopCall(service.name, relative, row["line"], row["name"], row["column"])
                )
            else:
                if (
                    not isinstance(row.get("parameter"), str)
                    or not isinstance(row.get("type"), str)
                    or type(row.get("validated")) is not bool
                    or "json" not in row
                    or row["json"] is not None
                    and type(row["json"]) is not bool
                ):
                    raise ScanError("JavaParser returned invalid payload facts")
                payloads.append(
                    JavaPayload(
                        service.name,
                        relative,
                        row["line"],
                        row["parameter"],
                        row["type"],
                        row["validated"],
                        row["json"],
                    )
                )
    return (
        tuple(controllers),
        tuple(endpoints),
        tuple(loops),
        tuple(payloads),
        tuple(views),
        tuple(iterations),
    )


def _decode_messages(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaMessage, ...]:
    messages: list[JavaMessage] = []
    if not isinstance(data.get("messages"), list):
        raise ScanError("JavaParser returned invalid messaging facts")
    for row in data["messages"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("file"), str)
            or type(row.get("line")) is not int
            or row["line"] < 1
            or row.get("framework") not in {"spring", "quarkus", "unsupported", "spring-custom"}
            or row.get("role") not in {"producer", "consumer"}
            or "names" not in row
            or not isinstance(row.get("limits"), list)
            or not all(isinstance(limit, str) for limit in row["limits"])
            or not (
                row.get("names") is None
                or isinstance(row["names"], list)
                and all(isinstance(name, str) for name in row["names"])
            )
        ):
            raise ScanError("JavaParser returned malformed messaging provenance")
        file = (directory / row["file"]).resolve()
        if not file.is_relative_to(target) or not file.is_file():
            raise ScanError("JavaParser messaging file escapes source")
        relative = file.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            messages.append(
                JavaMessage(
                    service.name,
                    relative,
                    row["line"],
                    row["framework"],
                    row["role"],
                    tuple(row["names"]) if row["names"] is not None else None,
                    tuple(row["limits"]),
                )
            )
    return tuple(messages)


def _decode_requests(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaRequest, ...]:
    requests: list[JavaRequest] = []
    if not isinstance(data.get("requests"), list):
        raise ScanError("JavaParser returned invalid request facts")
    for row in data["requests"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("file"), str)
            or row.get("kind") not in {"declaration", "call"}
            or type(row.get("first")) is not int
            or type(row.get("last")) is not int
            or row["first"] < 1
            or row["last"] < row["first"]
            or type(row.get("column")) is not int
            or row["column"] < 1
            or row.get("present") is not None
            and type(row["present"]) is not bool
            or row.get("type") is not None
            and not isinstance(row["type"], str)
            or row.get("media") is not None
            and (
                not isinstance(row["media"], list)
                or not all(isinstance(m, str) for m in row["media"])
            )
        ):
            raise ScanError("JavaParser returned invalid request provenance")
        file = (directory / row["file"]).resolve()
        if not file.is_relative_to(target) or not file.is_file():
            raise ScanError("JavaParser request file escapes source")
        relative = file.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            requests.append(
                JavaRequest(
                    relative,
                    row["first"],
                    row["last"],
                    JavaResponseKind(row["kind"]),
                    row["type"],
                    row["present"],
                    tuple(row["media"]) if row["media"] is not None else None,
                    row["column"],
                )
            )
    return tuple(requests)


def _decode_responses(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaResponse, ...]:
    responses: list[JavaResponse] = []
    for row in data["responses"]:
        if not isinstance(row, dict) or row.get("kind") not in {"declaration", "call"}:
            raise ScanError("JavaParser returned invalid response provenance")
        if (
            "media" not in row
            or row["media"] is not None
            and (
                not isinstance(row["media"], list)
                or not all(isinstance(m, str) and m for m in row["media"])
            )
        ):
            raise ScanError("JavaParser returned invalid response media provenance")
        file = (directory / row["file"]).resolve()
        if not file.is_relative_to(target) or not file.is_file():
            raise ScanError("JavaParser response file escapes source")
        relative = file.relative_to(target).as_posix()
        if owner(relative, services) == service.name:
            if (
                type(row["first"]) is not int
                or type(row["last"]) is not int
                or row["first"] < 1
                or row["last"] < row["first"]
                or type(row.get("column")) is not int
                or row["column"] < 1
            ):
                raise ScanError("Invalid JavaParser response location")
            responses.append(
                JavaResponse(
                    relative,
                    row["first"],
                    row["last"],
                    str(row["type"]),
                    JavaResponseKind(row["kind"]),
                    row["column"],
                    tuple(row["media"]) if row["media"] is not None else None,
                )
            )
    return tuple(responses)


def _decode_dtos(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
    serializer: SerializerKind,
    serializer_evidence: tuple[str, ...],
) -> tuple[tuple[JavaDto, ...], tuple[CoverageIssue, ...]]:
    dtos: list[JavaDto] = []
    coverage: list[CoverageIssue] = []
    for row in data["dtos"]:
        if not isinstance(row, dict) or not isinstance(row.get("file"), str):
            raise ScanError("JavaParser returned malformed file provenance")
        file = (directory / row["file"]).resolve()
        if not file.is_relative_to(target) or not file.is_file():
            raise ScanError("JavaParser file escapes target source")
        relative = file.relative_to(target).as_posix()
        if owner(relative, services) != service.name:
            continue
        line = row.get("line")
        if not isinstance(line, int) or line < 1:
            raise ScanError("JavaParser returned invalid source line")
        if "problem" in row:
            coverage.append(
                CoverageIssue(CoverageReason.UNSUPPORTED, relative, line, str(row["problem"]))
            )
            continue
        if "ignores_unknown" not in row or (
            row["ignores_unknown"] is not None and type(row["ignores_unknown"]) is not bool
        ):
            raise ScanError("JavaParser returned malformed unknown-property policy")
        try:
            fields = tuple(JavaField.parse(f) for f in row["fields"])
        except (ValueError, TypeError, KeyError) as exc:
            raise ScanError("JavaParser returned malformed wire fields") from exc
        if len({f.name for f in fields}) != len(fields) or any(f.line < 1 for f in fields):
            raise ScanError("JavaParser returned invalid DTO fields")
        dtos.append(
            JavaDto(
                service.name,
                relative,
                line,
                str(row["name"]),
                fields,
                tuple(row["limits"]),
                serializer,
                serializer_evidence,
                row["ignores_unknown"],
            )
        )
    return tuple(dtos), tuple(coverage)


def _decode_source_sizes(
    data: dict[str, Any],
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
) -> tuple[JavaSourceSize, ...]:
    rows = data.get("source_sizes")
    if not isinstance(rows, list):
        raise ScanError("JavaParser returned invalid source-size inventory")
    facts = []
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"file", "code_lines", "status"}
            or not isinstance(row["file"], str)
            or not row["file"]
            or Path(row["file"]).is_absolute()
            or ".." in Path(row["file"]).parts
            or not isinstance(row["status"], str)
            or row["status"] not in {"measured", "generated", "ambiguous_generation", "parse_error"}
            or (
                row["status"] == "measured"
                and (type(row["code_lines"]) is not int or row["code_lines"] < 0)
            )
            or (row["status"] != "measured" and row["code_lines"] is not None)
        ):
            raise ScanError("JavaParser returned invalid source-size facts")
        path = (directory / row["file"]).resolve()
        if not path.is_relative_to(target) or not path.is_file():
            raise ScanError("JavaParser source-size witness escapes source")
        relative = path.relative_to(target).as_posix()
        if relative in seen or not relative.endswith(".java"):
            raise ScanError("Duplicate or invalid source-size witness")
        seen.add(relative)
        if row["code_lines"] is not None and row["code_lines"] > len(
            path.read_text(encoding="utf-8").split("\n")
        ):
            raise ScanError("JavaParser source-size count exceeds physical source")
        if owner(relative, services) == service.name:
            facts.append(JavaSourceSize(relative, row["code_lines"], row["status"]))
    return tuple(facts)


def decode_java(
    data: Any,
    target: Path,
    directory: Path,
    service: Service,
    services: tuple[Service, ...],
    serializer: SerializerKind,
    serializer_evidence: tuple[str, ...],
) -> JavaFacts:
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("dtos"), list)
        or not isinstance(data.get("responses"), list)
    ):
        raise ScanError("JavaParser returned invalid facts")
    source_methods = _decode_source_methods(data, target, directory, service, services)
    http_calls = _decode_http_calls(data, target, directory, service, services)
    grpc_calls = _decode_grpc_calls(data, target, directory, service, services)
    grpc_bindings = _decode_grpc_bindings(data, target, directory, service, services)
    source_sizes = _decode_source_sizes(data, target, directory, service, services)
    clients, client_methods, coverage, customizations = _decode_capabilities(
        data, target, directory, service, services
    )
    controllers, endpoints, loops, payloads, views, iterations = _decode_structure(
        data, target, directory, service, services, serializer
    )
    messages = _decode_messages(data, target, directory, service, services)
    requests = _decode_requests(data, target, directory, service, services)
    responses = _decode_responses(data, target, directory, service, services)
    dtos, dto_coverage = _decode_dtos(
        data, target, directory, service, services, serializer, serializer_evidence
    )
    return JavaFacts(
        dtos,
        responses,
        coverage + dto_coverage,
        controllers,
        endpoints,
        loops,
        messages,
        payloads,
        requests,
        http_calls,
        client_methods,
        clients,
        customizations,
        source_methods,
        grpc_calls,
        source_sizes,
        grpc_bindings,
        _decode_data_access(data, target, directory, service, services),
        views,
        _decode_external_implementations(data, target, directory, service, services),
        iterations,
        *_decode_energy_remote(data, target, directory, service, services),
    )
