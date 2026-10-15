"""Credential-free database declaration facts shared by native and research checks."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.deployment import current_context
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.persistence.sqlite import sqlite_references
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.source import read_source_line, rule_path
from orchestrator.core.tooling.semgrep import run_semgrep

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
DB_URL_REGEX = re.compile(
    r"(jdbc:[^\s\"']+)|(mongodb(?:\+srv)?://[^\s\"']+)|(postgres(?:ql)?://[^\s\"']+)"
)


@dataclass(frozen=True, slots=True)
class DatabaseReference:
    service: str
    identity: str
    sources: tuple[SourceExcerpt, ...]


@dataclass(frozen=True, slots=True)
class DatabaseExtraction:
    references: tuple[DatabaseReference, ...]
    coverage: tuple[CoverageIssue, ...]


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


async def extract_databases(
    target: Path, services: tuple[Service, ...], *, cache: ExtractionCache | None = None
) -> DatabaseExtraction:
    """Resolve source references, not active profiles or proven runtime connections."""
    scan = await run_semgrep(target, rule_path("persistency-rules.yml"), cache=cache)
    sources: dict[tuple[str, str], list[SourceExcerpt]] = defaultdict(list)
    coverage = []
    for finding in scan.findings:
        content = read_source_line(finding.path, finding.line)
        match = DB_URL_REGEX.search(content)
        if not match:
            continue
        database = normalize_database(match[0])
        relative = finding.path.relative_to(target)
        service = owner(relative.as_posix(), services)
        if service is None or any(
            part.lower() in IGNORED_DIRECTORIES for part in relative.parts[:-1]
        ):
            continue
        if database is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    relative.as_posix(),
                    finding.line,
                    "Database identity is dynamic, local, multi-host or unsupported; sharing cannot be established.",
                )
            )
            continue
        # URL query parameters can contain credentials without a user-info section.
        redacted = content.replace(match[0], database)
        sources[service, database].append(
            SourceExcerpt(
                relative.as_posix(),
                finding.line,
                redacted,
                service
                + (
                    " (credentials redacted)"
                    if "@" in match[0] or "?" in match[0]
                    else " (URL normalized)"
                    if redacted != content
                    else ""
                ),
            )
        )
    references, sqlite_coverage = sqlite_references(target, services)
    context = current_context(target, cache=cache)
    selected_inputs = {i.path for i in context.inputs} if context else None
    for reference in references:
        if selected_inputs is not None and reference.file not in selected_inputs:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    reference.file,
                    1,
                    f"{reference.service}: SQLite storage mapping is outside the selected deployment context; its storage identity is unknown in this deployment.",
                )
            )
            continue
        sources[reference.service, reference.identity].extend(reference.sources)
    return DatabaseExtraction(
        tuple(
            DatabaseReference(service, database, tuple(dict.fromkeys(excerpts)))
            for (service, database), excerpts in sorted(sources.items())
        ),
        tuple(dict.fromkeys((*coverage, *sqlite_coverage))),
    )
