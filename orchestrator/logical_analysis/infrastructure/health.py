"""Selected container declaration review, without executing health checks."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.health import HealthState
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class HealthDeclarationValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.HEALTH_DECLARATIONS
    specificity_name = "Health declarations"
    description = "Review selected container health declarations, not runtime health."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        inventory = model.health
        if not inventory.deployments and not inventory.coverage:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Selected container health inventory was not acquired.",
            )
        findings = []
        coverage = list(inventory.coverage)
        notes = []
        for deployment in inventory.deployments:
            for check in deployment.checks:
                identity = f"{deployment.service} / {deployment.subject} / {check.kind}"
                if check.state is HealthState.UNKNOWN:
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED,
                            check.file or ".",
                            check.line,
                            f"{identity}: declaration or image inheritance is unresolved; runtime health is unknown.",
                        )
                    )
                elif check.state is HealthState.DECLARED:
                    notes.append(
                        f"{identity}: declared at {check.file}:{check.line}; endpoint correctness and runtime health are unverified."
                    )
                else:
                    findings.append(
                        Violation(
                            severity=Severity.WARNING,
                            rule_id=RuleId.HEALTH_DECLARATION,
                            file=check.file,
                            line_number=check.line,
                            line_content="",
                            issue=f"Health declaration review candidate: {identity} is {check.state.value}. Review whether this check is appropriate; runtime health is not established.",
                            presentation=FindingPresentation(
                                identity=(deployment.service, deployment.subject, check.kind),
                                title="Selected container health declaration review candidate",
                                category="health declaration",
                                entities=(
                                    ReportEntity("Service", deployment.service),
                                    ReportEntity("Container", deployment.subject),
                                    ReportEntity("Check", check.kind),
                                    ReportEntity("Declaration state", check.state.value),
                                ),
                            ),
                        )
                    )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            notes=tuple(notes),
        )
