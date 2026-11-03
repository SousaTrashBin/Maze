"""Bounded Compose environment evaluation, without shell or host environment access."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_EXPRESSION = re.compile(rf"({_NAME})(:?[-+?])?(.*)", re.DOTALL)
_ASSIGNMENT = re.compile(rf"(?:export\s+)?({_NAME})(?:\s*[=:]\s*(.*))?")
_MAX_EXPANSION = 65536


def interpolate(value: str, variables: dict[str, str | None], depth: int = 0) -> str | None:
    if depth > 32 or len(value) > _MAX_EXPANSION:
        return None
    result = []
    size = 0
    index = 0
    while index < len(value):
        if value[index] != "$":
            result.append(value[index])
            size += 1
            index += 1
            continue
        if value[index : index + 2] == "$$":
            result.append("$")
            size += 1
            index += 2
            continue
        if value[index : index + 2] == "${":
            end, nesting = index + 2, 1
            while end < len(value) and nesting:
                nesting += (value[end] == "{") - (value[end] == "}")
                end += 1
            if nesting:
                return None
            match = _EXPRESSION.fullmatch(value[index + 2 : end - 1])
            if match is None:
                return None
            name, operator, operand = match.groups()
            if operator is None and operand:
                return None
        else:
            match = re.match(_NAME, value[index + 1 :])
            if match is None:
                return None
            name, operator, operand = match[0], None, ""
            end = index + 1 + len(name)
        if name in variables and variables[name] is None:
            return None
        present = name in variables
        selected = variables.get(name)
        usable = present and (bool(selected) if operator and operator.startswith(":") else True)
        if operator and operator.endswith("-"):
            selected = selected if usable else interpolate(operand, variables, depth + 1)
        elif operator and operator.endswith("+"):
            selected = interpolate(operand, variables, depth + 1) if usable else ""
        elif operator and operator.endswith("?") and not usable:
            return None
        if selected is None:
            return None
        size += len(selected)
        if size > _MAX_EXPANSION:
            return None
        result.append(selected)
        index = end
    return "".join(result)


def _local(root: Path, directory: Path, value: str) -> Path:
    candidate = directory / value
    if (
        not candidate.resolve().is_relative_to(root)
        or candidate.is_absolute()
        and Path(value).is_absolute()
    ):
        raise ValueError("Compose environment file is outside the repository")
    cursor = candidate
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError("Compose environment file contains symbolic links")
        cursor = cursor.parent
    return candidate


def _file(
    path: Path, variables: dict[str, str | None], previous: dict[str, str | None] | None = None
) -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    if path.stat().st_size > 1048576:
        raise ValueError("Compose environment file exceeds the supported size limit")
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _ASSIGNMENT.fullmatch(line)
        if match is None:
            raise ValueError(f"Unsupported Compose environment syntax: {path.name}:{number}")
        key, value = match.groups()
        if value is None:
            values[key] = None
            continue
        literal = value.startswith("'")
        if value.startswith(("'", '"')):
            quoted = re.fullmatch(r"(['\"])((?:\\.|(?!\1).)*)\1\s*(?:#.*)?", value)
            if quoted is None:
                # shortcut: multiline quotes are rejected; extend when a fixture requires them.
                raise ValueError(f"Unsupported Compose environment quoting: {path.name}:{number}")
            quote, value = quoted.groups()
            escapes = (
                {"\\'": "'"}
                if quote == "'"
                else {'\\"': '"', "\\\\": "\\", "\\n": "\n", "\\r": "\r", "\\t": "\t"}
            )
            value = re.sub(r"\\.", lambda m, escapes=escapes: escapes.get(m[0], m[0]), value)
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key] = (
            value if literal else interpolate(value, (previous or {}) | values | variables)
        )
    return values


@dataclass(frozen=True, slots=True)
class ComposeEnvironment:
    values: tuple[tuple[str, str], ...]
    unresolved: tuple[str, ...]
    inputs: tuple[str, ...]


def read_environment(root: Path, compose: Path, declaration: dict[str, Any]) -> ComposeEnvironment:
    variables, environment_inputs = project_variables(root, compose)
    inputs = list(environment_inputs)
    explicit: dict[str, str | None] = {}
    inline = declaration.get("environment")
    if inline is None:
        inline = {}
    if isinstance(inline, list):
        pairs: dict[str, Any] = {}
        for entry in inline:
            if not isinstance(entry, str):
                raise ValueError("Invalid Compose environment entry")
            key, separator, value = entry.partition("=")
            pairs[key] = value if separator else None
        inline = pairs
    if not isinstance(inline, dict):
        raise ValueError("Invalid Compose environment declaration")
    for key, value in inline.items():
        if not isinstance(key, str) or not key:
            raise ValueError("Invalid Compose environment name")
        if value is None:
            explicit[key] = variables.get(key)
        elif isinstance(value, (str, int, float, bool)):
            explicit[key] = interpolate(str(value), variables)
        else:
            raise ValueError("Invalid Compose environment value")
    values: dict[str, str | None] = {}
    files = declaration.get("env_file")
    if files is None:
        files = []
    if isinstance(files, (str, dict)):
        files = [files]
    if not isinstance(files, list):
        raise ValueError("Invalid Compose env_file declaration")
    for entry in files:
        required = True
        if isinstance(entry, dict):
            if set(entry) - {"path", "required"}:
                raise ValueError("Unsupported Compose env_file options")
            required = entry.get("required", True)
            entry = entry.get("path")
        if not isinstance(entry, str) or type(required) is not bool:
            raise ValueError("Invalid Compose env_file entry")
        resolved = interpolate(entry, variables)
        if resolved is None:
            raise ValueError("Compose env_file path is unresolved")
        path = _local(root, compose.parent, resolved)
        if not path.is_file():
            if required:
                raise ValueError("Required Compose environment file is missing")
            continue
        values.update(_file(path, explicit | variables, values))
        inputs.append(path.relative_to(root).as_posix())
    values.update(explicit)
    return ComposeEnvironment(
        tuple(sorted((k, v) for k, v in values.items() if v is not None)),
        tuple(sorted(k for k, v in values.items() if v is None)),
        tuple(dict.fromkeys(inputs)),
    )


def project_variables(root: Path, compose: Path) -> tuple[dict[str, str | None], tuple[str, ...]]:
    dotenv = _local(root, compose.parent, ".env")
    variables = _file(dotenv, {}) if dotenv.is_file() else {}
    if any(key.startswith("COMPOSE_") for key in variables):
        raise ValueError("Compose project-control variables in .env are not yet supported")
    return variables, (dotenv.relative_to(root).as_posix(),) if dotenv.is_file() else ()
