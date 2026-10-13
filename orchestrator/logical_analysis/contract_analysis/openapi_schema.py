from pathlib import Path

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


class OpenApiSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.OPENAPI_TOOLING

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Tooling Declaration"

    @property
    def description(self) -> str:
        return "Checks web modules for OpenAPI tooling, including local parent inheritance."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        violations = []
        for path, project in context.modules():
            if project.packaging == "pom":
                continue
            artifacts = [d.artifact_id for d in project.dependencies if d.scope != "test"]
            web = any(
                a.startswith(("spring-boot-starter-web", "quarkus-resteasy", "quarkus-rest"))
                and "client" not in a
                for a in artifacts
            )
            api = any(
                any(
                    marker in a
                    for marker in ("springdoc-openapi", "springfox", "quarkus-smallrye-openapi")
                )
                for a in artifacts
            )
            api |= any(
                any(marker in p.artifact_id for marker in ("openapi", "swagger"))
                for p in project.plugins
            )
            if web and (not api):
                violations.append(
                    Violation(
                        rule_id=RuleId.OPENAPI_TOOLING,
                        severity=Severity.WARNING,
                        file=str(path),
                        line_number=0,
                        line_content=project.artifact_id,
                        presentation=FindingPresentation(
                            identity=(
                                path.relative_to(Path(target_dir).resolve()).as_posix(),
                                project.group_id,
                                project.artifact_id,
                            ),
                            title="Web module without declared OpenAPI tooling",
                            category="tooling declaration",
                            entities=(
                                ReportEntity("Module", f"{project.group_id}:{project.artifact_id}"),
                                ReportEntity(
                                    "Manifest",
                                    path.relative_to(Path(target_dir).resolve()).as_posix(),
                                ),
                            ),
                        ),
                        issue="Web module has no declared OpenAPI tooling. External parent/transitive dependencies are not resolved.",
                    )
                )
        return self.result(violations)
