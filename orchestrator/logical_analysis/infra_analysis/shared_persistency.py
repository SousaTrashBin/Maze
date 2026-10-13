from collections import defaultdict

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.persistence.databases import DatabaseExtraction, normalize_database
from orchestrator.core.presentation import FindingPresentation, ReportEntity, SourceExcerpt
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.infra_analysis.base_infra import InfraAnalysisValidator


class SharedPersistencyValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.SHARED_PERSISTENCY

    """Detects shared databases using identities that never contain credentials."""

    normalize_database = staticmethod(normalize_database)

    @property
    def specificity_name(self) -> str:
        return "Shared Persistency Analysis"

    @property
    def description(self) -> str:
        return "Finds distinct service directories connected to the same database."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        extraction = await context.databases()
        return self.validate_facts(extraction)

    def validate_facts(self, extraction: DatabaseExtraction) -> ValidationResult:
        connections: dict[str, set[str]] = defaultdict(set)
        source_excerpts: dict[str, list[SourceExcerpt]] = defaultdict(list)
        for reference in extraction.references:
            connections[reference.identity].add(reference.service)
            source_excerpts[reference.identity].extend(reference.sources)
        violations = [
            Violation(
                rule_id=RuleId.SHARED_DATABASE,
                severity=Severity.WARNING,
                file="Multiple Services",
                line_number=0,
                presentation=FindingPresentation(
                    identity=(database, *sorted(services)),
                    title="Shared database reference",
                    category="shared database",
                    sources=tuple(
                        sorted(
                            set(source_excerpts[database]),
                            key=lambda s: (s.file, s.line, s.label, s.content),
                        )
                    ),
                    entities=(
                        ReportEntity("Database", database),
                        ReportEntity(
                            "Services", ", ".join(sorted(services)), tuple(sorted(services))
                        ),
                    ),
                ),
                line_content=f"Shared by: {', '.join(sorted(services))}",
                issue=f"Shared database: '{database}' is referenced by {len(services)} services.",
            )
            for database, services in sorted(connections.items())
            if len(services) > 1
        ]
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            coverage=extraction.coverage,
        )
