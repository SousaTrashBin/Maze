"""Source, rule and implementation identities for portable preparation."""

import hashlib
from pathlib import Path

from orchestrator.core.code2dfd import source_identity
from orchestrator.core.java_tools import JAVA_HELPERS
from orchestrator.core.source import contained as contained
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
    inputs = {path.relative_to(root): path for path in sources}
    for helper in JAVA_HELPERS:
        files = helper.sources(root)
        inputs.update(
            (Path("tools/java") / path.relative_to(files[0].parent), path) for path in files
        )
    digest = hashlib.sha256()
    for name, path in sorted(inputs.items()):
        digest.update(name.as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
