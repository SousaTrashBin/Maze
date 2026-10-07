import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import discover_services, owner
from orchestrator.core.source import read_source_line, rule_path
from orchestrator.core.storage import sqlite_references
from orchestrator.logical_analysis.infra_analysis.base_infra import InfraAnalysisValidator

DEFAULT_DATABASE_PORTS = {
    "postgres": 5432,
    "mysql": 3306,
    "mariadb": 3306,
    "mongodb": 27017,
    "mongodb+srv": None,
}
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
IGNORED_DIRECTORIES = frozenset(
    {
        "config",
        "docs",
        "scripts",
        "docker",
        "k8s",
        "deploy",
        "kubernetes",
        "test",
        "tests",
        "infra",
        "helm",
        "ci",
        "pipeline",
        "charts",
        "manifests",
    }
)


class SharedPersistencyValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.SHARED_PERSISTENCY

    """Detects shared databases using identities that never contain credentials."""

    DB_URL_REGEX = re.compile(
        r"(jdbc:[^\s\"']+)|(mongodb(?:\+srv)?://[^\s\"']+)|(postgres(?:ql)?://[^\s\"']+)"
    )

    @staticmethod
    def normalize_database(raw_url: str) -> str | None:
        value = raw_url.removeprefix("jdbc:")
        if "$" in value or ":mem:" in value or "memory:" in value:
            return None
        try:
            url = urlsplit(value)
            scheme = url.scheme.lower().replace("postgresql", "postgres")
            if scheme not in DEFAULT_DATABASE_PORTS or not url.hostname or not url.path.strip("/"):
                return None
            if url.hostname.lower() in LOCAL_HOSTS or "," in url.netloc:
                return None
            port = url.port or DEFAULT_DATABASE_PORTS[scheme]
            return f"{scheme}://{url.hostname.lower()}:{port}/{url.path.strip('/')}"
        except ValueError:
            return None

    @property
    def specificity_name(self) -> str:
        return "Shared Persistency Analysis"

    @property
    def description(self) -> str:
        return "Finds distinct service directories connected to the same database."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        scan = await run_semgrep(target, rule_path("persistency-rules.yml"))
        services = discover_services(target)
        connections: dict[str, set[str]] = defaultdict(set)
        coverage_issues: list[CoverageIssue] = []
        for finding in scan.findings:
            match = self.DB_URL_REGEX.search(read_source_line(finding.path, finding.line))
            if not match:
                continue
            database = self.normalize_database(match[0])
            relative = finding.path.relative_to(target)
            service = owner(relative.as_posix(), services)
            if service is None or any(
                part.lower() in IGNORED_DIRECTORIES for part in relative.parts[:-1]
            ):
                continue
            if database is None:
                coverage_issues.append(
                    CoverageIssue(
                        CoverageReason.DYNAMIC_DESTINATION,
                        relative.as_posix(),
                        finding.line,
                        "Database identity is dynamic, local, multi-host or unsupported; sharing cannot be established.",
                    )
                )
                continue
            connections[database].add(service)
        references, coverage = sqlite_references(target, services)
        for reference in references:
            connections[reference.identity].add(reference.service)
        violations = [
            Violation(
                severity=Severity.WARNING,
                file="Multiple Services",
                line_number=0,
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
            coverage=(*coverage_issues, *coverage),
        )
