"""Source extraction limits; target preparation and execution are not supported."""

from enum import StrEnum
from pathlib import Path

from orchestrator.core.coverage import CoverageIssue, CoverageReason


class AnalysisBasis(StrEnum):
    SOURCE = "source"


def source_limitations(target: Path) -> tuple[CoverageIssue, ...]:
    from orchestrator.core.discovery.maven import projects

    return tuple(
        CoverageIssue(
            CoverageReason.UNSUPPORTED,
            path.relative_to(target).as_posix(),
            1,
            "Declared provider code generation is unavailable in source-only analysis; missing generated interfaces remain unknown.",
        )
        for path, project in projects(target)
        if any(
            dependency.artifact_id == "quarkus-openapi-generator-server"
            for dependency in project.dependencies
        )
    )
