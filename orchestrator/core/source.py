"""Small shared helpers for source locations and bundled rules."""

from pathlib import Path

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.presentation import SourceExcerpt

RULES_DIRECTORY = Path(__file__).resolve().parent.parent / "rules"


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
    target: Path, file: str, line: int, label: str = ""
) -> tuple[SourceExcerpt, ...]:
    """Retain one known source line inside the analyzed tree, or no excerpt."""
    root = target.resolve()
    path = (root / file).resolve()
    if line < 1 or not path.is_relative_to(root):
        return ()
    try:
        with path.open(encoding="utf-8") as stream:
            for number, content in enumerate(stream, 1):
                if number == line:
                    content = content.rstrip("\r\n")
                    return (SourceExcerpt(file, line, content, label),) if content else ()
    except (OSError, UnicodeError):
        pass
    return ()
