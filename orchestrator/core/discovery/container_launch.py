"""Bounded Java launch declarations, without interpreting shells or running commands."""

import posixpath
import re
from dataclasses import dataclass
from typing import Any


def launch_tokens(value: Any) -> tuple[str, ...]:
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    if value == "":
        return ()
    # shortcut: nonempty string commands stay opaque; extend with tested shell semantics.
    return ("${MAZE_UNRESOLVED}",)


@dataclass(frozen=True, slots=True)
class JavaLaunch:
    artifact: str | None = None
    limits: tuple[str, ...] = ()


def java_launch(
    entrypoint: tuple[str, ...] | None,
    command: tuple[str, ...] | None,
    directory: str | None,
    *,
    required: bool = False,
) -> JavaLaunch:
    if entrypoint is None and command is None and not required:
        return JavaLaunch()
    tokens = (*entrypoint, *(command or ())) if entrypoint else command or ()
    unknown = JavaLaunch(limits=("dockerfile_startup",))
    if not tokens or posixpath.basename(tokens[0]) != "java":
        return unknown
    if any(any(c in t for c in "$\\\0\r\n") or t.startswith(("-D", "@", "--")) for t in tokens):
        return unknown
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token == "-jar":
            if index + 1 >= len(tokens):
                return unknown
            jar = tokens[index + 1]
            if not jar.endswith(".jar") or any(c in jar for c in "*?["):
                return unknown
            artifact = (
                posixpath.normpath(posixpath.join(directory or "/", jar))
                if jar.startswith("/") or directory is not None
                else None
            )
            return JavaLaunch(artifact)
        if token in {"-cp", "-classpath"}:
            index += 2
            continue
        if re.fullmatch(r"-X(?:ms|mx|ss)[0-9]+[kKmMgG]?", token):
            index += 1
            continue
        if re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", token):
            return JavaLaunch()
        return unknown
    return unknown
