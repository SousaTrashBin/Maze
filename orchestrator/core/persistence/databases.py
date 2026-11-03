"""Credential-free database declaration facts shared by native and research checks."""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.config import environment_spellings, read_config
from orchestrator.core.discovery.deployment import DeploymentContext, current_context
from orchestrator.core.discovery.property_resolution import configuration_barrier
from orchestrator.core.discovery.resolution import expand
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
DATABASE_KEYS = frozenset(
    {
        "spring.datasource.url",
        "spring.data.mongodb.uri",
        "quarkus.datasource.jdbc.url",
        "quarkus.datasource.reactive.url",
    }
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
    if any(c in value for c in "${}#") or ":mem:" in value or "memory:" in value:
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


def _selected_databases(
    target: Path,
    services: tuple[Service, ...],
    context: DeploymentContext,
    cache: ExtractionCache | None,
) -> DatabaseExtraction:
    references = []
    coverage = []
    for service in services:
        selection = context.service_for(target / service.root)
        if selection is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    service.root,
                    1,
                    "Database configuration has no selected service deployment context.",
                )
            )
            continue
        config = read_config(target / service.root, cache=cache)
        environment = dict(selection.environment)
        for key in DATABASE_KEYS - config.keys():
            values = {
                value
                for n in environment_spellings(key, selection.framework)
                if (value := environment.get(n)) is not None
            }
            if values:
                config[key] = next(iter(values)) if len(values) == 1 else "${MAZE_CONFLICT}"
        for key, raw in sorted(config.items()):
            if key in environment or not (
                key in DATABASE_KEYS
                or re.search(r"(?:datasource|mongodb)\..*(?:url|uri|connection-string)$", key)
                or DB_URL_REGEX.search(raw)
            ):
                continue
            database = (
                normalize_database(expand(config, raw))
                if not configuration_barrier(config)
                else None
            )
            if database is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.DYNAMIC_DESTINATION,
                        selection.config_files[0],
                        1,
                        f"{service.name}: selected database setting {key} is unresolved or unsupported; sharing cannot be established.",
                    )
                )
                continue
            # Effective values can come from environment overrides, not a literal source span.
            references.append(DatabaseReference(service.name, database, ()))
    return DatabaseExtraction(tuple(dict.fromkeys(references)), tuple(coverage))


async def extract_databases(
    target: Path, services: tuple[Service, ...], *, cache: ExtractionCache | None = None
) -> DatabaseExtraction:
    """Resolve selected configuration or unselected declarations, not runtime connections."""
    scan = await run_semgrep(target, rule_path("persistency-rules.yml"), cache=cache)
    sources: dict[tuple[str, str], list[SourceExcerpt]] = defaultdict(list)
    coverage: list[CoverageIssue] = []
    context = current_context(target, cache=cache)
    if context is not None:
        selected = _selected_databases(target, services, context, cache)
        for selected_reference in selected.references:
            sources[selected_reference.service, selected_reference.identity].extend(
                selected_reference.sources
            )
        coverage.extend(selected.coverage)
    for finding in scan.findings:
        if context is not None:
            continue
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
    references, sqlite_coverage = sqlite_references(target, services, cache=cache)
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
