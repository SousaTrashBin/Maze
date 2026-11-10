"""Owned production Java size facts; never drop unknown application population."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.inventory import BuildModule, ModuleRole
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.inputs import JavaAnalysisInputs
from orchestrator.core.java.models import JavaFacts

EXCLUDED_PARTS = frozenset(
    {
        "test",
        "tests",
        "vendor",
        "vendored",
        "third_party",
        "third-party",
        "generated",
        "generated-sources",
        "gen",
    }
)


@dataclass(frozen=True, slots=True)
class ServiceSize:
    service: str
    root: str
    code_lines: int | None
    source_files: int | None
    inputs: tuple[str, ...]
    excluded: tuple[str, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()


def service_sizes(
    services: tuple[Service, ...],
    modules: tuple[BuildModule, ...],
    java: JavaFacts,
    inputs: tuple[JavaAnalysisInputs, ...],
) -> tuple[ServiceSize, ...]:
    by_root = {m.root: m for m in modules}
    sources = {i.service: i.sources for i in inputs}
    counts = {s.file: s for s in java.source_sizes}
    result = []
    for service in services:
        if {p.lower() for p in PurePosixPath(service.root).parts} & EXCLUDED_PARTS:
            continue
        module = by_root.get(service.root)
        if module and module.role in {ModuleRole.LIBRARY, ModuleRole.AGGREGATOR}:
            continue
        gaps = []
        if module is None or module.role is not ModuleRole.APPLICATION:
            gaps.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    service.root,
                    0,
                    "Application ownership/Java production scope is unresolved for size measurement.",
                )
            )
        selected = []
        excluded = []
        lines = 0
        for identity in sources.get(service.name, ()):
            path = PurePosixPath(identity.path).relative_to(service.root)
            parts = {p.lower() for p in path.parts}
            fact = counts.get(identity.path)
            if parts & EXCLUDED_PARTS or fact and fact.status == "generated":
                excluded.append(identity.path)
                continue
            if path.parts[:3] != ("src", "main", "java"):
                gaps.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        identity.path,
                        0,
                        "Non-conventional Java production source scope is unresolved for size measurement.",
                    )
                )
                continue
            selected.append(identity.path)
            if fact is None or fact.code_lines is None:
                gaps.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        identity.path,
                        0,
                        "Java parsing or generation ownership is unresolved; size is incomplete.",
                    )
                )
            else:
                lines += fact.code_lines
        if not sources.get(service.name):
            gaps.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED_SOURCE,
                    service.root,
                    0,
                    "No owned Java source inventory; this application cannot join a complete measured population.",
                )
            )
        result.append(
            ServiceSize(
                service.name,
                service.root,
                None if gaps else lines,
                None if gaps else len(selected),
                tuple(sorted(selected)),
                tuple(sorted(excluded)),
                tuple(gaps),
            )
        )
    return tuple(result)
