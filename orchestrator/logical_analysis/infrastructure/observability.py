"""Informational source observations for bounded observability declarations."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.discovery.observability import ObservabilityKind
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class ObservabilityDeclarationValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.OBSERVABILITY_DECLARATIONS
    specificity_name = "Observability declarations"
    description = "Records supported local logging and scrape declarations."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        findings = []
        for declaration in model.observability.declarations:
            logging = declaration.kind is ObservabilityKind.LOG_FILE
            title = (
                "Spring Boot 1.5 file logging declared"
                if logging
                else "Prometheus static scrape target declared"
            )
            findings.append(
                Violation(
                    severity=Severity.INFO,
                    rule_id=RuleId.OBSERVABILITY_DECLARATION,
                    file=declaration.file,
                    line_number=declaration.line,
                    line_content="",
                    issue=f"{title} for {declaration.service}. Effective runtime logging, collection and monitoring remain unverified.",
                    presentation=FindingPresentation(
                        identity=(
                            declaration.kind,
                            declaration.service,
                            declaration.file,
                            str(declaration.line),
                            declaration.subject,
                        ),
                        title=title,
                        category="observability declaration",
                        entities=(
                            ReportEntity("Service", declaration.service),
                            ReportEntity("Declaration", declaration.subject),
                        ),
                        sources=(
                            *source_excerpt(model.source_files, declaration.file, declaration.line),
                            *(
                                excerpt
                                for witness in declaration.witnesses
                                for excerpt in source_excerpt(
                                    model.source_files, witness.file, witness.line, witness.reason
                                )
                            ),
                        ),
                    ),
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=model.observability.coverage,
            notes=(
                "Local declaration presence is informational. Effective runtime logging, collection and monitoring remain unverified.",
            ),
        )
