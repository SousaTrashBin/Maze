"""Read target contents once; source analyzers work on a disposable captured copy."""

import hashlib
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from orchestrator.core.coverage import CoverageIssue, CoverageReason

IGNORED = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".cache",
        ".gradle",
        ".idea",
        ".vscode",
        ".vs",
        ".maze-preparation",
        "target",
        "build",
        "dist",
        ".pytest_cache",
    }
)
IGNORED_SUFFIXES = frozenset(
    {
        ".class",
        ".jar",
        ".war",
        ".ear",
        ".zip",
        ".gz",
        ".tgz",
        ".tar",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".swf",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".odg",
        ".pages",
        ".jks",
        ".bson",
        ".swp",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".mp4",
        ".mp3",
        ".so",
        ".dylib",
        ".exe",
        ".dll",
        ".pyc",
        ".log",
        ".md",
        ".rst",
        ".csv",
        ".tsv",
        ".iml",
        ".ipr",
        ".iws",
    }
)


def layout_parts(parts: Sequence[str]) -> tuple[str, ...]:
    """Folders that describe project layout; below src/<set>/<language> they are package names."""
    parts = tuple(parts)
    for index, part in enumerate(parts):
        if part == "src":
            return parts[: index + 3]
    return parts


# Inputs some analyzer reads. Undecodable files of these kinds fail the scan; any other
# undecodable file (web assets, broker or database state) is excluded and reported.
ANALYZED_SUFFIXES = frozenset(
    {
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".gradle",
        ".xml",
        ".properties",
        ".yml",
        ".yaml",
        ".json",
        ".proto",
        ".conf",
        ".py",
        ".env",
        ".ini",
        ".toml",
        ".cfg",
        ".txt",
        ".sql",
        ".sh",
    }
)
ANALYZED_NAMES = ("Dockerfile", "Containerfile", "Jenkinsfile", ".env")


def analyzed(name: str) -> bool:
    path = PurePosixPath(name)
    return path.suffix.lower() in ANALYZED_SUFFIXES or path.name.startswith(ANALYZED_NAMES)


@dataclass(frozen=True, slots=True)
class CapturedInputs:
    files: Mapping[str, bytes]
    file_hashes: Mapping[str, str]
    text: Mapping[str, str]
    coverage: tuple[CoverageIssue, ...]
    fingerprint: str
    revision: str
    name: str
    excluded: tuple[CoverageIssue, ...] = ()

    def materialize(self, directory: Path) -> None:
        for name, content in self.files.items():
            destination = directory / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)


def _inventory(root: Path) -> dict[str, tuple[int, int, int, int, int]]:
    result = {}
    for directory, children, names in root.walk():
        relative = directory.relative_to(root).as_posix()
        parts = directory.relative_to(root).parts
        children[:] = sorted(
            name
            for name in children
            if (relative == "." and name == ".github")
            or (relative == ".github" and name == "workflows")
            or (
                relative not in {".github", ".github/workflows"}
                and not (name in IGNORED and len(layout_parts((*parts, name))) > len(parts))
            )
        )
        for name in (*children, *names):
            path = directory / name
            if path.is_symlink():
                raise ValueError(f"Symbolic links are unsupported: {path.relative_to(root)}")
        for name in sorted(names):
            path = directory / name
            if relative.startswith(".github/") or relative == ".github":
                if relative != ".github/workflows" or path.suffix not in {".yml", ".yaml"}:
                    continue
            if (
                path.suffix.lower() in IGNORED_SUFFIXES
                or name == ".DS_Store"
                or name.startswith("._")
                or not path.is_file()
            ):
                continue
            stat = path.stat()
            result[path.relative_to(root).as_posix()] = (
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            )
    return result


def _git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None

    return result.stdout.strip() or None if result.returncode == 0 else None


def capture(root: Path) -> CapturedInputs:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Source directory does not exist")
    before = _inventory(root)
    files = {}
    file_hashes = {}
    text = {}
    coverage = []
    excluded = []
    digest = hashlib.sha256()
    for name in sorted(before):
        content = (root / name).read_bytes()
        files[name] = content
        file_digest = hashlib.sha256(content)
        file_hashes[name] = file_digest.hexdigest()
        digest.update(name.encode() + b"\0")
        digest.update(file_digest.digest())
        try:
            if b"\0" in content:
                raise UnicodeError("Binary-looking input")
            try:
                text[name] = content.decode("utf-8")
            except UnicodeDecodeError:
                # Legacy Java properties may use ISO-8859-1. Keep other undecodable
                # inputs and binary-looking properties on the fail-closed path.
                if not name.casefold().endswith(".properties") or any(
                    (byte < 32 and byte not in b"\t\n\r\f") or 127 <= byte < 160 for byte in content
                ):
                    raise
                text[name] = content.decode("iso-8859-1")
        except UnicodeError:
            if analyzed(name):
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        name,
                        1,
                        "Captured input is undecodable or binary-looking; UTF-8 text and analysis are unavailable for this file.",
                    )
                )
            else:
                excluded.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED_SOURCE,
                        name,
                        1,
                        "Non-analyzed asset is undecodable or binary-looking and was excluded from analysis.",
                    )
                )
    if _inventory(root) != before:
        raise ValueError("Source changed while capturing inputs; retry on a stable checkout")
    revision = _git(root, "rev-parse", "HEAD") or "unknown"
    return CapturedInputs(
        files=MappingProxyType(files),
        file_hashes=MappingProxyType(file_hashes),
        text=MappingProxyType(text),
        coverage=tuple(coverage),
        excluded=tuple(excluded),
        fingerprint=digest.hexdigest(),
        revision=revision,
        name=root.name,
    )
