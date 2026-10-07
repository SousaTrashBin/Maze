from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.maven import projects
from orchestrator.core.models import Severity, ValidationResult, Violation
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

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        violations = []
        for path, project in projects(target_dir):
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
                        severity=Severity.WARNING,
                        file=str(path),
                        line_number=0,
                        line_content=project.artifact_id,
                        issue="Web module has no declared OpenAPI tooling. External parent/transitive dependencies are not resolved.",
                    )
                )
        return self.result(violations)
