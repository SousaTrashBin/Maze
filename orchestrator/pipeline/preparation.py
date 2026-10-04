"""Portable extraction artifacts bound to source, baseline, and rule fingerprints."""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import networkx as nx

from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.maven import MavenDependency, MavenPlugin, MavenProject, projects
from orchestrator.core.models import Severity
from orchestrator.core.scanner import SemgrepFinding, SemgrepScan, run_semgrep
from orchestrator.core.services import Service, discover_services, owner
from orchestrator.core.source import rule_path
from orchestrator.logical_analysis.contract_analysis.openapi_specs import OpenApiSpecRepository
from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
    UnresolvedCall,
)

SCHEMA_VERSION = 1
FINGERPRINT_IGNORED = frozenset({".git", ".github", ".venv", "node_modules", "__pycache__"})
RULES = (
    "infra-rules.yml",
    "persistency-rules.yml",
    "contract-rules.yml",
    "json-schema-rules.yml",
    "crudy-service-rules.yml",
    "graph-rules.yml",
)


def fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part in FINGERPRINT_IGNORED for part in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"Symbolic links are not supported in prepared source: {relative}")
        if path.is_file():
            digest.update(relative.as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def rules_fingerprint() -> str:
    return hashlib.sha256(b"".join(rule_path(name).read_bytes() for name in RULES)).hexdigest()


def contained(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact path escapes source directory")
    return path


@dataclass(slots=True)
class PreparedAnalysis:
    cache: ExtractionCache
    services: tuple[Service, ...]
    affected: tuple[str, ...]
    changes: tuple[str, ...] | None
    source_fingerprint: str
    baseline_fingerprint: str | None
    rule_fingerprint: str
    baseline: Path | None
    sample: str = "local"
    source_revision: str = "local"

    def verify(self) -> None:
        if fingerprint(self.cache.target) != self.source_fingerprint:
            raise ValueError("Prepared source changed; rerun preparation")
        if rules_fingerprint() != self.rule_fingerprint:
            raise ValueError("Prepared rules changed; rerun preparation")
        if self.baseline is not None and fingerprint(self.baseline) != self.baseline_fingerprint:
            raise ValueError("Prepared baseline changed; rerun preparation")

    def to_dict(self) -> dict[str, Any]:
        target = self.cache.target
        graph = self.cache.graph
        return {
            "schema_version": SCHEMA_VERSION,
            "sample": self.sample,
            "source_revision": self.source_revision,
            "source_fingerprint": self.source_fingerprint,
            "baseline_fingerprint": self.baseline_fingerprint,
            "rule_fingerprint": self.rule_fingerprint,
            "services": [{"name": s.name, "root": s.root} for s in self.services],
            "affected": list(self.affected),
            "changes": self.changes,
            "graph": {
                "nodes": sorted(graph.nodes),
                "edges": sorted(graph.edges),
                "unresolved": [
                    {"file": str(call.file), "line": call.line}
                    for call in graph.graph.get("unresolved_calls", ())
                ],
            },
            # No source lines, configuration values, or Maven properties are persisted.
            "scans": {
                rule: [
                    {
                        "path": finding.path.relative_to(target).as_posix(),
                        "line": finding.line,
                        "message": finding.message,
                        "severity": finding.severity.value,
                        "check_id": finding.check_id,
                    }
                    for finding in scan.findings
                ]
                for rule, scan in self.cache.scans.items()
                if rule != "graph-rules.yml"
            },
            "maven": [
                {
                    "path": path.relative_to(target).as_posix(),
                    "group": project.group_id,
                    "artifact": project.artifact_id,
                    "packaging": project.packaging,
                    "dependencies": [
                        {"group": d.group_id, "artifact": d.artifact_id, "scope": d.scope}
                        for d in project.dependencies
                    ],
                    "plugins": [p.artifact_id for p in project.plugins],
                }
                for path, project in self.cache.maven.get(target, ())
            ],
            "specs": self.cache.specs.get(target, {}),
            "baseline_specs": self.cache.specs.get(self.baseline, {}),
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2) + "\n")

    @classmethod
    def load(cls, path: Path, target: Path, baseline: Path | None = None) -> "PreparedAnalysis":
        data = json.loads(path.read_text())
        if data["schema_version"] != SCHEMA_VERSION:
            raise ValueError("Unsupported preparation schema")
        target = target.resolve()
        baseline = baseline.resolve() if baseline is not None else None
        if (data["baseline_fingerprint"] is not None) != (baseline is not None):
            raise ValueError("Supply the same baseline used during preparation")
        cache = ExtractionCache(target)
        for rule, findings in data["scans"].items():
            if rule not in RULES:
                raise ValueError("Unknown prepared rule")
            cache.scans[rule] = SemgrepScan(
                tuple(
                    SemgrepFinding(
                        path=contained(target, f["path"]),
                        line=f["line"],
                        message=f["message"],
                        severity=Severity(f["severity"]),
                        check_id=f["check_id"],
                    )
                    for f in findings
                )
            )
        if set(cache.scans) != set(RULES) - {"graph-rules.yml"}:
            raise ValueError("Prepared scan set is incomplete")
        cache.maven[target] = tuple(
            (
                contained(target, p["path"]),
                MavenProject(
                    group_id=p["group"],
                    artifact_id=p["artifact"],
                    packaging=p["packaging"],
                    properties=MappingProxyType({}),
                    dependencies=tuple(
                        MavenDependency(d["group"], d["artifact"], d["scope"])
                        for d in p["dependencies"]
                    ),
                    plugins=tuple(MavenPlugin(name) for name in p["plugins"]),
                ),
            )
            for p in data["maven"]
        )
        cache.specs[target] = data["specs"]
        if baseline is not None:
            cache.specs[baseline] = data["baseline_specs"]
        graph = nx.DiGraph()
        graph.add_nodes_from(data["graph"]["nodes"])
        graph.add_edges_from(data["graph"]["edges"])
        graph.graph["unresolved_calls"] = tuple(
            UnresolvedCall(Path(call["file"]), call["line"]) for call in data["graph"]["unresolved"]
        )
        cache.graph = graph
        services = tuple(Service(s["name"], s["root"]) for s in data["services"])
        for service in services:
            contained(target, service.root)
        prepared = cls(
            cache,
            services,
            tuple(data["affected"]),
            tuple(data["changes"]) if data["changes"] is not None else None,
            data["source_fingerprint"],
            data["baseline_fingerprint"],
            data["rule_fingerprint"],
            baseline,
            data["sample"],
            data["source_revision"],
        )
        prepared.verify()
        return prepared


async def prepare(
    target: Path, baseline: Path | None = None, changes: tuple[str, ...] | None = None
) -> PreparedAnalysis:
    target = target.resolve()
    if not target.is_dir():
        raise ValueError("Source directory does not exist")
    baseline = baseline.resolve() if baseline is not None else None
    if baseline is not None and not baseline.is_dir():
        raise ValueError("Baseline directory does not exist")
    before = fingerprint(target)
    baseline_hash = fingerprint(baseline) if baseline else None
    cache = ExtractionCache(target)
    with extraction_scope(cache):
        await asyncio.gather(*(run_semgrep(target, rule_path(rule)) for rule in RULES))
        tuple(projects(target))
        services = discover_services(target)
        cache.graph = await GraphAnalysisValidator.get_graph(target)
        repository = OpenApiSpecRepository()
        repository.load(target)
        if baseline is not None:
            repository.load(baseline)
    affected = {s.name for s in services}
    if changes is not None:
        affected = set()
        for path in changes:
            # Unknown/root changes (including removed services) conservatively affect all.
            service = owner(path, services)
            if service is None:
                affected = {s.name for s in services}
                break
            affected.add(service)
        if cache.graph.graph.get("unresolved_calls"):
            # An unresolved destination may be an affected local service.
            affected = {s.name for s in services}
        for service in tuple(affected):
            affected.update(nx.ancestors(cache.graph, service))
    prepared = PreparedAnalysis(
        cache,
        services,
        tuple(sorted(affected)),
        changes,
        before,
        baseline_hash,
        rules_fingerprint(),
        baseline,
    )
    prepared.verify()
    return prepared
