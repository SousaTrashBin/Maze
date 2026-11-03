"""Typed adapter for the pinned Code2DFD fork's local, headless extraction."""

import hashlib
import json
import tempfile
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.deployment import DestinationKind
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.source import source_identity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool, tool_versions

if TYPE_CHECKING:
    from orchestrator.core.communication.http import HttpClientBinding


class FlowKind(StrEnum):
    HTTP = "HTTP"
    MESSAGE = "MESSAGE"
    DATABASE = "DATABASE"
    DEPLOYMENT = "DEPLOYMENT"
    UNKNOWN = "UNKNOWN"


class ArchitectureOrigin(StrEnum):
    UPSTREAM = "upstream"
    QUARKUS = "quarkus"
    SUPPLIED_BINDING = "supplied_binding"


class MetadataScope(StrEnum):
    RELATIONSHIP = "relationship"
    DECLARATION = "declaration"


class LocationScope(StrEnum):
    RELATIONSHIP = "relationship"
    CALL = "call"


@dataclass(frozen=True, slots=True)
class ArchitectureLocation:
    evidence_id: str
    file: str
    line: int
    span: tuple[int, int] | None
    scope: LocationScope


@dataclass(frozen=True, slots=True)
class ArchitectureNode:
    name: str
    service: str | None
    root: str | None
    stereotypes: tuple[str, ...]
    file: str | None
    line: int


@dataclass(frozen=True, slots=True)
class ArchitectureFlow:
    sender: str
    receiver: str | None
    source: str | None
    destination: str | None
    kind: FlowKind
    stereotypes: tuple[str, ...]
    file: str | None
    line: int
    relationship_id: str
    locations: tuple[ArchitectureLocation, ...]
    origin: ArchitectureOrigin
    metadata_scope: MetadataScope
    destination_kind: DestinationKind = DestinationKind.UNKNOWN
    resolution_detail: str = ""


@dataclass(frozen=True, slots=True)
class ArchitectureExtraction:
    revision: str
    source_fingerprint: str
    nodes: tuple[ArchitectureNode, ...]
    flows: tuple[ArchitectureFlow, ...]
    coverage: tuple[CoverageIssue, ...]
    context_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def verify_binding_agreement(
    facts: ArchitectureExtraction,
    bindings: tuple["HttpClientBinding", ...],
    services: tuple[Service, ...],
    selected_roots: frozenset[str],
) -> None:
    """A context digest alone must not authorize unrelated or altered call evidence."""
    selected = {s.name for s in services if s.root in selected_roots}
    expected = {
        (b.source, b.file, b.line): b
        for b in bindings
        if b.source in selected and b.check_id == "annotated-http-client"
    }
    observed = {}
    for flow in facts.flows:
        if flow.source not in selected or flow.kind is not FlowKind.HTTP:
            continue
        if flow.origin is not ArchitectureOrigin.SUPPLIED_BINDING:
            if any(
                (flow.source, location.file, location.line) in expected
                for location in flow.locations
            ):
                raise ValueError("Selected annotated HTTP evidence must identify supplied bindings")
            continue
        for location in flow.locations:
            key = (flow.source, location.file, location.line)
            if key not in expected or key in observed:
                raise ValueError("Code2DFD selected HTTP evidence lacks a unique shared binding")
            binding = expected[key]
            if (flow.destination, flow.destination_kind, flow.resolution_detail) != (
                binding.destination,
                binding.destination_kind,
                binding.resolution_detail,
            ) and not (
                flow.destination is None
                and flow.destination_kind is DestinationKind.UNKNOWN
                and flow.resolution_detail
                == "Explicit destination has no unique recovered engine node."
            ):
                raise ValueError("Code2DFD and shared client-binding evidence disagree")
            observed[key] = flow
    for key, binding in expected.items():
        if sum(n.service == binding.source for n in facts.nodes) == 1 and key not in observed:
            raise ValueError("Code2DFD omitted a selected source-owned client binding")


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Code2DFD identity must be a nonempty string")
    return value


def _labels(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("Code2DFD stereotypes must be a list")
    return tuple(sorted({_text(item) for item in value}))


def _location(file: Any, line: Any, target: Path) -> tuple[str | None, int]:
    if file is None and (line is None or type(line) is int and line == 0):
        return None, 0
    relative = Path(_text(file))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Code2DFD evidence escapes source")
    path = target / relative
    if not path.is_file() or not path.resolve().is_relative_to(target):
        raise ValueError("Code2DFD evidence file is missing or escapes source")
    if line is None or type(line) is int and line == 0:
        return relative.as_posix(), 0
    if type(line) is not int or line < 1:
        raise ValueError("Code2DFD evidence requires a positive line")
    if line > len(path.read_text(encoding="utf-8").splitlines()):
        raise ValueError("Code2DFD evidence line is outside source")
    return relative.as_posix(), line


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _flow_locations(row: dict[str, Any], target: Path) -> tuple[ArchitectureLocation, ...]:
    values = row["locations"]
    if not isinstance(values, list):
        raise ValueError("Code2DFD locations must be a list")
    locations = []
    for value in values:
        if not isinstance(value, dict) or set(value) != {
            "evidence_id",
            "file",
            "line",
            "span",
            "scope",
        }:
            raise ValueError("Invalid Code2DFD witness schema")
        file, line = _location(value["file"], value["line"], target)
        if file is None:
            raise ValueError("Code2DFD witness must identify a file")
        span = value["span"]
        if span is not None and (
            not isinstance(span, list)
            or len(span) != 2
            or any(type(v) is not int for v in span)
            or not 0 <= span[0] <= span[1]
        ):
            raise ValueError("Invalid Code2DFD witness span")
        locations.append(
            ArchitectureLocation(
                _text(value["evidence_id"]),
                file,
                line,
                tuple(span) if span is not None else None,
                LocationScope(value["scope"]),
            )
        )
    plain = [{"file": w.file, "line": w.line, "span": w.span, "scope": w.scope} for w in locations]
    ordered = sorted(plain, key=lambda w: (w["file"], w["line"], w["span"] or (-1, -1)))
    if plain != ordered or len(set(locations)) != len(locations):
        raise ValueError("Code2DFD witnesses must be ordered and distinct")
    identity = _digest(
        [
            row["sender"],
            row["receiver"],
            _labels(row["stereotypes"]),
            row["origin"],
            row["metadata_scope"],
            plain,
        ]
    )
    if row["relationship_id"] != identity or any(
        w.evidence_id != _digest([identity, value])
        for w, value in zip(locations, plain, strict=True)
    ):
        raise ValueError("Code2DFD evidence identity does not match its contents")
    primary = (locations[0].file, locations[0].line) if locations else (None, 0)
    if (row["file"], row["line"]) != primary:
        raise ValueError("Code2DFD primary location disagrees with witnesses")
    return tuple(locations)


def _kind(labels: tuple[str, ...], file: str | None) -> FlowKind:
    # Some upstream broker links also carry restful_http. Preserve their real kind.
    if any("message_" in label for label in labels):
        return FlowKind.MESSAGE
    if "jdbc" in labels or any("database" in label for label in labels):
        return FlowKind.DATABASE
    if file is not None and Path(file).suffix in {".yaml", ".yml"}:
        return FlowKind.DEPLOYMENT
    if "restful_http" in labels:
        return FlowKind.HTTP
    return FlowKind.UNKNOWN


def _parse_nodes(
    rows: list[Any], target: Path, services: tuple[Service, ...]
) -> tuple[list[ArchitectureNode], list[CoverageIssue]]:
    nodes: list[ArchitectureNode] = []
    coverage: list[CoverageIssue] = []
    roots = {s.root: s.name for s in services}
    for row in rows:
        name = _text(row["name"])
        labels = _labels(row["stereotypes"])
        file, line = _location(row["file"], row["line"], target)
        root = row["root"]
        if root is not None:
            root = Path(_text(root)).as_posix()
            if Path(root).is_absolute() or ".." in Path(root).parts:
                raise ValueError("Code2DFD service root escapes source")
        service = roots.get(root) if root is not None else None
        if service is None and "internal" in labels and file is not None:
            service = owner(file, services)
        nodes.append(ArchitectureNode(name, service, root, labels, file, line))
        if service is None and "internal" in labels:
            coverage.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    file or ".",
                    line,
                    "Code2DFD component has no unambiguous MAZE service owner.",
                )
            )
    return nodes, coverage


def _parse_flows(
    rows: list[Any], target: Path, services: tuple[Service, ...], nodes: list[ArchitectureNode]
) -> tuple[list[ArchitectureFlow], list[CoverageIssue]]:
    coverage: list[CoverageIssue] = []
    owners: dict[str, set[str | None]] = {}
    for node in nodes:
        owners.setdefault(node.name, set()).add(node.service)

    def mapped(name: str | None) -> str | None:
        candidates = owners.get(name or "", set())
        return next(iter(candidates)) if len(candidates) == 1 else None

    flows: list[ArchitectureFlow] = []
    relationship_ids: set[str] = set()
    for row in rows:
        sender = _text(row["sender"])
        receiver = _text(row["receiver"]) if row["receiver"] is not None else None
        file, line = _location(row["file"], row["line"], target)
        labels = _labels(row["stereotypes"])
        locations = _flow_locations(row, target)
        relationship_id = _text(row["relationship_id"])
        if relationship_id in relationship_ids:
            raise ValueError("Duplicate Code2DFD relationship identity")
        relationship_ids.add(relationship_id)
        origin = ArchitectureOrigin(row["origin"])
        scope = MetadataScope(row["metadata_scope"])
        if (origin is ArchitectureOrigin.UPSTREAM) != (scope is MetadataScope.RELATIONSHIP):
            raise ValueError("Code2DFD metadata scope disagrees with its origin")
        source, destination = mapped(sender), mapped(receiver)
        kind = _kind(labels, file)
        status = DestinationKind(
            row.get("destination_kind", "internal" if destination else "unknown")
        )
        detail = row.get("resolution_detail", "")
        if not isinstance(detail, str) or (status is DestinationKind.INTERNAL) != (
            destination is not None
        ):
            raise ValueError("Inconsistent Code2DFD destination classification")
        if kind is FlowKind.HTTP and source is not None:
            if not locations:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.AMBIGUOUS_SERVICE,
                        ".",
                        0,
                        "Code2DFD HTTP flow has no source-owned call evidence; graph edge omitted.",
                    )
                )
            for witness in locations:
                if owner(witness.file, services) != source:
                    if witness.scope is LocationScope.CALL:
                        raise ValueError("Code2DFD HTTP witness is owned by another service")
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.AMBIGUOUS_SERVICE,
                            witness.file,
                            witness.line,
                            "Code2DFD relationship location is not caller-owned; graph edge omitted.",
                        )
                    )
                    continue
                if witness.line < 1:
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.AMBIGUOUS_SERVICE,
                            witness.file,
                            witness.line,
                            "Code2DFD HTTP witness lacks a known source line; graph edge omitted.",
                        )
                    )
                elif destination is None:
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.DYNAMIC_DESTINATION,
                            witness.file,
                            witness.line,
                            detail
                            or "Code2DFD HTTP destination is external, unresolved or ambiguous.",
                        )
                    )
        flows.append(
            ArchitectureFlow(
                sender,
                receiver,
                source,
                destination,
                kind,
                labels,
                file,
                line,
                relationship_id,
                locations,
                origin,
                scope,
                status,
                detail,
            )
        )
    return flows, coverage


def parse_engine_output(
    data: Any,
    target: Path,
    services: tuple[Service, ...],
    identity: str,
    context_fingerprint: str | None = None,
) -> ArchitectureExtraction:
    """Normalize external JSON without inventing services, calls or security findings."""
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != 3
        or data.get("engine") != "code2dfd"
        or any(not isinstance(data.get(key), list) for key in ("nodes", "flows", "coverage"))
        or not data["coverage"]
    ):
        raise ValueError("Invalid Code2DFD response schema")
    if data.get("context_fingerprint") != context_fingerprint:
        raise ValueError("Code2DFD deployment context fingerprint does not match")
    nodes, coverage = _parse_nodes(data["nodes"], target, services)
    flows, flow_coverage = _parse_flows(data["flows"], target, services, nodes)
    coverage.extend(flow_coverage)
    for row in data["coverage"]:
        file, line = row["file"], row["line"]
        if file != "." or type(line) is not int or line != 0:
            file, line = _location(file, line, target)
            if file is None:
                raise ValueError("Code2DFD coverage lacks a source location")
        coverage.append(CoverageIssue(CoverageReason.UNSUPPORTED, file, line, _text(row["detail"])))
    if not coverage:
        raise ValueError("Code2DFD extraction must declare its heuristic coverage")
    if services and not any(node.service is not None for node in nodes):
        coverage.append(
            CoverageIssue(
                CoverageReason.UNSUPPORTED_SOURCE,
                ".",
                0,
                "Code2DFD recovered no recognized application components.",
            )
        )
    return ArchitectureExtraction(
        dict(tool_versions())["code2dfd"],
        identity,
        tuple(nodes),
        tuple(flows),
        tuple(dict.fromkeys(coverage)),
        context_fingerprint,
    )


async def extract_code2dfd(
    target: Path, services: tuple[Service, ...], *, cache: ExtractionCache | None = None
) -> ArchitectureExtraction:
    from orchestrator.core.analysis.cache import current_cache

    cache = current_cache(cache)
    context = cache.deployment_context if cache is not None and cache.target == target else None
    identity = source_identity(target)
    with tempfile.TemporaryDirectory(prefix="maze-code2dfd-") as temporary:
        snapshot = target
        arguments = ["--target", str(snapshot)]
        if context is not None:
            if cache is None or cache.rest is None:
                raise ValueError("Explicit Code2DFD bindings require shared REST extraction")
            roots = {s.name: s.root for s in services}
            selected = {s.root for s in context.services}
            evidence = {
                "schema_version": 1,
                "context_fingerprint": context.fingerprint,
                "service_roots": sorted(selected),
                "bindings": [
                    {
                        "source_root": roots[b.source],
                        "destination_root": roots[b.destination] if b.destination else None,
                        "file": b.file,
                        "line": b.line,
                        "destination_kind": b.destination_kind,
                        "resolution_detail": b.resolution_detail,
                    }
                    for b in cache.rest.clients
                    if b.check_id == "annotated-http-client" and roots[b.source] in selected
                ],
            }
            binding_path = Path(temporary) / "client-bindings.json"
            binding_path.write_text(json.dumps(evidence))
            arguments.extend(("--client-bindings", str(binding_path)))
        payload = await run_tool("code2dfd", *arguments, cwd=Path(temporary))
        try:
            facts = parse_engine_output(
                json.loads(payload),
                target,
                services,
                identity,
                context.fingerprint if context else None,
            )
            return facts
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            raise ScanError(
                "Code2DFD returned invalid or incomplete structural evidence: " + str(exc)
            ) from exc


def architecture_from_dict(data: dict[str, Any]) -> ArchitectureExtraction:
    """Decode the MAZE artifact boundary; ownership is revalidated below."""
    return ArchitectureExtraction(
        data["revision"],
        data["source_fingerprint"],
        tuple(
            ArchitectureNode(**{**n, "stereotypes": tuple(n["stereotypes"])}) for n in data["nodes"]
        ),
        tuple(
            ArchitectureFlow(
                **{
                    **f,
                    "kind": FlowKind(f["kind"]),
                    "stereotypes": tuple(f["stereotypes"]),
                    "destination_kind": DestinationKind(f["destination_kind"]),
                    "locations": tuple(
                        ArchitectureLocation(
                            **{
                                **w,
                                "span": tuple(w["span"]) if w["span"] is not None else None,
                                "scope": LocationScope(w["scope"]),
                            }
                        )
                        for w in f["locations"]
                    ),
                    "origin": ArchitectureOrigin(f["origin"]),
                    "metadata_scope": MetadataScope(f["metadata_scope"]),
                }
            )
            for f in data["flows"]
        ),
        tuple(
            CoverageIssue(**{**c, "reason": CoverageReason(c["reason"])}) for c in data["coverage"]
        ),
        data.get("context_fingerprint"),
    )


def verify_architecture(
    target: Path,
    facts: ArchitectureExtraction,
    services: tuple[Service, ...],
    identity: str,
    context_fingerprint: str | None = None,
) -> None:
    if facts.revision != dict(tool_versions())["code2dfd"] or facts.source_fingerprint != identity:
        raise ValueError("Prepared Code2DFD identity changed; rerun preparation")
    raw = {
        "context_fingerprint": facts.context_fingerprint,
        "schema_version": 3,
        "engine": "code2dfd",
        "nodes": [
            {key: value for key, value in asdict(n).items() if key != "service"}
            for n in facts.nodes
        ],
        "flows": [
            {
                key: value
                for key, value in asdict(f).items()
                if key not in {"source", "destination", "kind"}
            }
            for f in facts.flows
        ],
        "coverage": [
            {"file": c.file, "line": c.line, "detail": c.detail}
            for c in facts.coverage
            if c.reason is CoverageReason.UNSUPPORTED
        ],
    }
    normalized = parse_engine_output(
        json.loads(json.dumps(raw)), target, services, identity, context_fingerprint
    )
    if (
        normalized.nodes != facts.nodes
        or normalized.flows != facts.flows
        or set(normalized.coverage) != set(facts.coverage)
    ):
        raise ValueError("Prepared Code2DFD ownership or flow meaning is inconsistent")
