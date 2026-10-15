"""Source-only adapter for the pinned AutoOAS research engine."""

import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.core.source import SNAPSHOT_IGNORED, source_identity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool


@dataclass(frozen=True, slots=True)
class AutoOasOperation:
    path: str
    method: str
    file: str
    line: int
    declaring_type: str
    method_signature: str

    @classmethod
    def parse(cls, value: Any) -> "AutoOasOperation":
        keys = {"path", "method", "file", "line", "declaring_type", "method_signature"}
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError("Invalid AutoOAS operation witness")
        if (
            any(not isinstance(value[k], str) or not value[k] for k in keys - {"line"})
            or type(value["line"]) is not int
            or value["line"] < 1
            or value["method"]
            not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
            or not value["path"].startswith("/")
            or Path(value["file"]).is_absolute()
            or ".." in Path(value["file"]).parts
            or not re.fullmatch(
                r"[\w$]+\((?:[\w.$\[\]]+(?:,[\w.$\[\]]+)*)?\)", value["method_signature"]
            )
        ):
            raise ValueError("Invalid AutoOAS operation identity or location")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class AutoOasDocument:
    document: str
    coverage: tuple[str, ...]
    operations: tuple[AutoOasOperation, ...]


def source_files(root: Path, sources: tuple[str, ...]) -> tuple[str, ...]:
    files: set[str] = set()
    for relative in sources:
        path = root / relative
        candidates = path.rglob("*.java") if path.is_dir() else (path,)
        files.update(p.relative_to(root).as_posix() for p in candidates if p.is_file())
    return tuple(sorted(files))


def parse_output(
    data: Any,
    files: tuple[str, ...],
    framework: str,
    context_path: str,
    profile: str,
) -> AutoOasDocument:
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != 2
        or data.get("engine") != "autooas"
        or data.get("framework") != framework
        or data.get("context_path") != context_path
        or data.get("profile") != profile
        or data.get("files") != list(files)
        or not isinstance(data.get("coverage"), list)
        or not data["coverage"]
        or not all(isinstance(c, str) and c.strip() for c in data["coverage"])
    ):
        raise ValueError("Invalid AutoOAS identity, source inventory or coverage")
    document = data.get("document")
    if (
        not isinstance(document, dict)
        or not str(document.get("openapi", "")).startswith("3.")
        or not isinstance(document.get("paths"), dict)
        or not document["paths"]
    ):
        raise ValueError("AutoOAS recovered no supported OpenAPI operations")
    return AutoOasDocument(
        json.dumps(document, sort_keys=True, separators=(",", ":")),
        tuple(data["coverage"]),
        parse_operations(data.get("operations"), files, document),
    )


def parse_operations(
    data: Any, files: tuple[str, ...], document: dict[str, Any]
) -> tuple[AutoOasOperation, ...]:
    if not isinstance(data, list):
        raise ValueError("AutoOAS lacks operation source witnesses")
    operations = tuple(AutoOasOperation.parse(row) for row in data)
    keys = {
        (path, method.upper())
        for path, item in document["paths"].items()
        if isinstance(item, dict)
        for method in item
        if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
    }
    if (
        len(set(operations)) != len(operations)
        or {(o.path, o.method) for o in operations} != keys
        or any(o.file not in files for o in operations)
    ):
        raise ValueError("AutoOAS operation inventory disagrees with owned source witnesses")
    return operations


async def generate_autooas(
    root: Path, sources: tuple[str, ...], framework: str, context_path: str, profile: str
) -> AutoOasDocument:
    root = root.resolve()
    identity = source_identity(root)
    files = source_files(root, sources)
    with tempfile.TemporaryDirectory(prefix="maze-autooas-") as temporary:
        snapshot = Path(temporary) / "source"
        shutil.copytree(root, snapshot, ignore=shutil.ignore_patterns(*SNAPSHOT_IGNORED))
        if source_identity(snapshot) != identity:
            raise ScanError("AutoOAS snapshot differs from the selected source")
        output = await run_tool(
            "autooas",
            str(snapshot),
            framework,
            context_path,
            profile,
            *sources,
            cwd=Path(temporary),
        )
        if source_identity(root) != identity or source_identity(snapshot) != identity:
            raise ScanError("Source changed during AutoOAS extraction")
        try:
            result = parse_output(json.loads(output), files, framework, context_path, profile)
            for operation in result.operations:
                if operation.line > len((root / operation.file).read_text().splitlines()):
                    raise ValueError("AutoOAS source witness is outside its file")
            return result
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            raise ScanError("AutoOAS returned invalid or incomplete provider evidence") from exc
