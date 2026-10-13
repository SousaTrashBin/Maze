"""Source and compiled-artifact identities for MAZE's isolated Java helpers."""

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class JavaHelper:
    name: str
    entry_point: str
    package: str
    source_key: str
    identity_key: str

    def sources(self, root: Path) -> tuple[Path, ...]:
        directory = root / "tools/java"
        return (
            directory / f"{self.entry_point}.java",
            *sorted((directory / "src/main/java/maze" / self.package).rglob("*.java")),
        )

    def classes(self, tools: Path) -> Path:
        return tools / "classes" / self.name

    def source_fingerprint(self, root: Path) -> str:
        return _fingerprint(root, self.sources(root))

    def class_fingerprint(self, tools: Path) -> str:
        directory = self.classes(tools)
        if not (directory / f"{self.entry_point}.class").is_file():
            raise ValueError("Missing Java helper entry point")
        return _fingerprint(
            directory, tuple(sorted(p for p in directory.rglob("*") if p.is_file()))
        )


JAVA_HELPERS = (
    JavaHelper("javaparser", "MazeJavaFacts", "facts", "helper_source", "java_helper"),
    JavaHelper("smallrye", "MazeOpenApi", "openapi", "openapi_source", "openapi_helper"),
)


def java_helper(name: str) -> JavaHelper:
    for helper in JAVA_HELPERS:
        if helper.name == name:
            return helper
    raise ValueError(f"Unknown Java helper: {name}")


def _fingerprint(root: Path, paths: tuple[Path, ...]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        if path.is_symlink():
            raise ValueError("Symbolic links are not supported in Java helpers")
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
