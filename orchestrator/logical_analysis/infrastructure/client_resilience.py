"""Model-only, version-bounded timeout/circuit-breaker candidates."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java.models import HttpReceiverKind
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class ClientResilienceValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.CLIENT_RESILIENCE
    specificity_name = "Client resilience"
    description = "Review version-bounded direct-client timeout and circuit-breaker evidence."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        findings = []
        coverage = list(model.rest.coverage)
        supported = {
            (f.file, f.declaration_line) for f in model.resilience if f.framework != "grpc"
        }
        for client in model.rest.clients:
            if (client.file, client.line) not in supported:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        client.file,
                        client.line,
                        "Unsupported client/transport or unresolved annotation; effective timeout and circuit breaker are unknown.",
                    )
                )
        operations = {(f.file, f.line, f.column) for f in model.resilience}
        declared_names = {(m.file, m.first, m.column): m.name for m in model.java.client_methods}
        unsupported = {
            (operation.file, operation.line, operation.column): operation.call_name
            or declared_names.get((operation.file, operation.line, operation.column))
            for operation in model.rest.operations
            if (operation.file, operation.line, operation.column) not in operations
        } | {
            (call.file, call.line, call.column): call.name
            for call in model.java.http_calls
            if call.receiver is not HttpReceiverKind.OTHER
            and (call.file, call.line, call.column) not in operations
        }
        coverage.extend(
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                file,
                line,
                "Unsupported direct HTTP operation/transport; timeout and circuit-breaker protection are unknown."
                + (
                    f" Source identity: {name or 'unresolved'} at column {column}."
                    if bool(name) != bool(column)
                    else ""
                ),
                column=column if name else 0,
                call_name=name if column else None,
            )
            for (file, line, column), name in sorted(unsupported.items())
        )
        for fact in model.resilience:
            gaps = fact.coverage
            if fact.timeout is None or fact.circuit_breaker is None:
                gaps = (
                    *gaps,
                    "Effective timeout or circuit breaker is unknown within the supported framework/version/configuration bounds.",
                )
            coverage.extend(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    fact.file,
                    fact.line,
                    gap,
                    column=fact.column if fact.framework == "grpc" else 0,
                    call_name=fact.operation if fact.framework == "grpc" else None,
                )
                for gap in dict.fromkeys(gaps)
            )
            if fact.timeout is not False or fact.circuit_breaker is not False:
                continue
            findings.append(
                Violation(
                    severity=Severity.WARNING,
                    file=fact.file,
                    line_number=fact.line,
                    line_content="",
                    issue=f"Client protection candidate: {fact.source} {fact.client}.{fact.operation} has neither a bounded response timeout nor a circuit breaker in the selected configuration.",
                    details=tuple(
                        f"{e.kind}: {e.file}:{e.line} · {e.key}: {e.detail}" for e in fact.evidence
                    ),
                    rule_id=RuleId.MICROFRESHENER_WOBBLY,
                    presentation=FindingPresentation(
                        identity=(fact.source, fact.client, fact.operation, fact.evidence_id),
                        title="Direct-client protection candidate",
                        category="client resilience",
                        entities=(
                            ReportEntity("Consumer", fact.source),
                            ReportEntity("Destination", fact.destination or "unresolved"),
                            ReportEntity("Operation", fact.client + "." + fact.operation),
                            ReportEntity("Framework", fact.framework),
                            ReportEntity("Timeout", "proven absent"),
                            ReportEntity("Circuit breaker", "proven absent"),
                        ),
                        sources=source_excerpt(
                            model.source_files, fact.file, fact.line, fact.source
                        ),
                    ),
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            notes=(
                "Static operation/configuration/build witnesses only. Dependency presence alone does not prove protection; retries, general RestTemplate/custom transports and runtime behavior are outside this check. No energy estimate is inferred.",
            ),
        )
