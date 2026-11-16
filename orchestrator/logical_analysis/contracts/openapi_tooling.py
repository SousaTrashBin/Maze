from pathlib import Path

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.inventory import ModuleRole
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class OpenApiSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.OPENAPI_TOOLING

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Tooling Declaration"

    @property
    def description(self) -> str:
        return "Checks web modules for OpenAPI tooling, including local parent inheritance."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        violations = []
        coverage = []
        notes = []
        roles = {module.root: module.role for module in model.application_inventory}
        for project in model.modules:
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
                role = roles.get(Path(project.path).parent.as_posix(), ModuleRole.UNKNOWN)
                if role in {ModuleRole.LIBRARY, ModuleRole.AGGREGATOR}:
                    notes.append(
                        f"{project.path}: {role.value} module; application OpenAPI-tooling check is not applicable."
                    )
                    continue
                if role is ModuleRole.UNKNOWN:
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED,
                            project.path,
                            0,
                            "Web module application ownership is unresolved; tooling absence is a declaration observation, not an established application defect.",
                        )
                    )
                violations.append(
                    Violation(
                        rule_id=RuleId.OPENAPI_TOOLING,
                        severity=Severity.WARNING,
                        file=project.path,
                        line_number=0,
                        line_content=project.artifact_id,
                        presentation=FindingPresentation(
                            identity=(
                                project.path,
                                project.group_id,
                                project.artifact_id,
                            ),
                            title="Web module without declared OpenAPI tooling",
                            category="tooling declaration",
                            entities=(
                                ReportEntity("Module", f"{project.group_id}:{project.artifact_id}"),
                                ReportEntity(
                                    "Manifest",
                                    project.path,
                                ),
                            ),
                        ),
                        issue="Web module has no declared OpenAPI tooling. External parent/transitive dependencies are not resolved.",
                    )
                )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            coverage=tuple(coverage),
            notes=tuple(notes),
        )
