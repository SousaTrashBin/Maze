"""Consistent diagnostic text at external tool and domain boundaries."""

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DiagnosticNotice:
    """Presentation metadata; never supplies analysis outcomes or policy inputs."""

    code: str
    message: str
    scopes: tuple[str, ...] = ()
    help: str = ""
    debug_only: bool = False


def normalize_message(value: str) -> str:
    """Keep diagnostic prose on one line without modifying source evidence."""
    return " ".join(value.split())


_MISSING_FIELD = re.compile(
    r'Previously present field "(\d+)" with name "([^"]+)" on message "([^"]+)" '
    r'was deleted without reserving the (name|number) "[^"]+"\.'
)
_RENAMED_FIELD = re.compile(
    r'Field "(\d+)" on message "([^"]+)" changed name from "([^"]+)" to "([^"]+)"\.'
)


def buf_message(message: str) -> str:
    """Describe differences against a reference without assuming runtime roles."""
    message = normalize_message(message)
    if missing := _MISSING_FIELD.fullmatch(message):
        number, name, payload, reservation = missing.groups()
        return (
            f"Message '{payload}' is missing field '{name}' (#{number}); "
            f"its {reservation} is not reserved."
        )
    if renamed := _RENAMED_FIELD.fullmatch(message):
        number, payload, old, new = renamed.groups()
        return (
            f"Message '{payload}' names field #{number} '{new}'; the reference schema uses '{old}'."
        )
    return message
