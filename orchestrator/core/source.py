"""Small shared helpers for source locations and bundled rules."""

import hashlib
from collections.abc import Mapping
from pathlib import Path

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.presentation import SourceExcerpt

SNAPSHOT_IGNORED = frozenset({".git", ".github", ".venv", "node_modules", "__pycache__"})

RULES_DIRECTORY = Path(__file__).resolve().parent.parent / "rules"


def contained(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact path escapes source directory")
    return path


def rule_path(filename: str) -> Path:
    path = RULES_DIRECTORY / filename
    if not path.is_file():
        raise FileNotFoundError(f"Bundled rule file does not exist: {filename}")
    return path


def read_source_line(path: TargetPath, line_number: int) -> str:
    """Read a single source line; display an explicit placeholder if unavailable."""
    try:
        with Path(path).open(encoding="utf-8") as source:
            for number, line in enumerate(source, start=1):
                if number == line_number:
                    return line.strip()
    except (OSError, UnicodeError):
        pass
    return "Code snippet unavailable"


def source_excerpt(
    target: Path | Mapping[str, str],
    file: str,
    line: int,
    label: str = "",
    *,
    end_line: int | None = None,
) -> tuple[SourceExcerpt, ...]:
    """Retain the finding line or an explicit source span."""
    stop = line if end_line is None else end_line
    if line < 1 or stop < line:
        return ()
    if isinstance(target, Mapping):
        content = target.get(file)
        if content is None:
            return ()
        lines = content.splitlines()[line - 1 : stop]
    else:
        root = target.resolve()
        path = (root / file).resolve()
        if not path.is_relative_to(root):
            return ()
        lines = []
        try:
            with path.open(encoding="utf-8") as stream:
                for number, content in enumerate(stream, 1):
                    if number >= line:
                        lines.append(content.rstrip("\r\n"))
                    if number >= stop:
                        break
        except (OSError, UnicodeError):
            return ()
    if len(lines) == stop - line + 1 and lines[0].strip():
        return (SourceExcerpt(file, line, "\n".join(lines), label, line),)
    return ()


def source_identity(directory: Path) -> str:
    """Use the same portable source identity for the original and isolated snapshot."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part in SNAPSHOT_IGNORED for part in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"Symbolic links are not supported in prepared source: {relative}")
        if path.is_file():
            digest.update(relative.as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
