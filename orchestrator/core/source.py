"""Small shared helpers for source locations and bundled rules."""

from pathlib import Path

from orchestrator.core.base_validator import TargetPath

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
