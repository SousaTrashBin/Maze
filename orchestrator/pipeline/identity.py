"""Source, rule and implementation identities for portable preparation."""

import hashlib
from pathlib import Path

from orchestrator.core.code2dfd import source_identity
from orchestrator.core.java_tools import JAVA_HELPERS
from orchestrator.core.source import rule_path

RULES = ("infra-rules.yml", "persistency-rules.yml", "graph-rules.yml")


def fingerprint(directory: Path) -> str:
    return source_identity(directory)


def rules_fingerprint() -> str:
    """Include newly extracted modules automatically; paths disambiguate equal basenames."""
    root = Path(__file__).resolve().parents[2]
    sources = [rule_path(name) for name in RULES]
    sources.append(root / "toolchain.lock.json")
    for package in ("core", "logical_analysis", "pipeline"):
        sources.extend((root / "orchestrator" / package).rglob("*.py"))
    sources.extend(path for helper in JAVA_HELPERS for path in helper.sources(root))
    digest = hashlib.sha256()
    for path in sorted(set(sources)):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def contained(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact path escapes source directory")
    return path
