from collections import defaultdict
from pathlib import Path

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.infra_analysis.base_infra import InfraAnalysisValidator


class SharedLibrariesValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.SHARED_LIBRARIES

    @property
    def specificity_name(self) -> str:
        return "Shared Libraries Analysis"

    @property
    def description(self) -> str:
        return "Finds repository-local Maven artifacts used by multiple modules."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        loaded = list(context.modules())
        internal = {(p.group_id, p.artifact_id) for _, p in loaded if p.packaging != "pom"}
        users = defaultdict(set)
        for path, project in loaded:
            if project.packaging == "pom":
                continue
            for dependency in project.dependencies:
                key = (dependency.group_id, dependency.artifact_id)
                if key in internal and dependency.scope != "test":
                    users[key].add(str(path.parent))
        violations = [
            Violation(
                rule_id=RuleId.SHARED_LIBRARY,
                severity=Severity.WARNING,
                file="pom.xml (Multiple Modules)",
                line_number=0,
                line_content=":".join(key),
                presentation=FindingPresentation(
                    identity=(
                        *key,
                        *(
                            Path(s).relative_to(Path(target_dir).resolve()).as_posix()
                            for s in sorted(services)
                        ),
                    ),
                    title="Repository-local library shared by modules",
                    category="shared artifact",
                    entities=(
                        ReportEntity("Artifact", ":".join(key)),
                        ReportEntity(
                            "Modules (may be libraries)",
                            ", ".join(
                                Path(s).relative_to(Path(target_dir).resolve()).as_posix()
                                for s in sorted(services)
                            ),
                            tuple(
                                Path(s).relative_to(Path(target_dir).resolve()).as_posix()
                                for s in sorted(services)
                            ),
                        ),
                    ),
                ),
                issue=f"Internal artifact shared by {len(services)} modules: {', '.join(sorted(services))}. Review coupling; modules may be libraries rather than services.",
            )
            for key, services in sorted(users.items())
            if len(services) > 1
        ]
        return self.result(violations)
