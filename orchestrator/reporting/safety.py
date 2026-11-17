"""Display untrusted source/tool text without executing terminal controls or credentials."""

import re
import unicodedata


def terminal_text(value: str) -> str:
    return "".join(
        (f"\\x{ord(character):02x}" if ord(character) < 256 else f"\\u{ord(character):04x}")
        if (ord(character) < 32 and character not in "\n\t")
        or 127 <= ord(character) <= 159
        or unicodedata.category(character) == "Cf"
        else character
        for character in value
    )


# Findings quote configuration lines verbatim; published reports must not carry their credentials.
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@\"'\\]*:)[^@\s/\"'\\]+@")
_SECRET_VALUE = re.compile(
    r"(?i)([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|credentials?)\s*[=:]\s*)(?!\$\{|\*\*\*)([^\s\"'\\,;}]+)"
)


def redact(value: str) -> str:
    """Mask URL passwords and values of secret-named keys; keep the rest of the line readable."""
    return _SECRET_VALUE.sub(r"\1***", _URL_USERINFO.sub(r"\1***@", value))
