from collections import defaultdict

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.maven import projects
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.logical_analysis.infra_analysis.base_infra import InfraAnalysisValidator


class SharedLibrariesValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.SHARED_LIBRARIES

    @property
    def specificity_name(self) -> str:
        return "Shared Libraries Analysis"

    @property
    def description(self) -> str:
        return "Finds repository-local Maven artifacts used by multiple modules."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        loaded = list(projects(target_dir))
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
                severity=Severity.WARNING,
                file="pom.xml (Multiple Modules)",
                line_number=0,
                line_content=":".join(key),
                issue=f"Internal artifact shared by {len(services)} modules: {', '.join(sorted(services))}. Review coupling; modules may be libraries rather than services.",
            )
            for key, services in sorted(users.items())
            if len(services) > 1
        ]
        return self.result(violations)
