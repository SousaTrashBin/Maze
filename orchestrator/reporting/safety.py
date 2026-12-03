"""Display untrusted source/tool text without executing terminal controls or credentials."""

import json
import re
import unicodedata
from typing import Any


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
_URL_USERINFO = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]{0,40}://[^/\s:@\"'\\]*:)(?!\$\{[\w.-]+\}@)(?:\$\{[^}\r\n]{0,200}\}|[^@\s/\"'\\])++@"
)

_SECRET_KEY = r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credentials?)"
_SECRET_VALUE = re.compile(
    rf"""(?ix)
    (?<![\w.\-])
    (?P<key>
        (?P<key_quote>\\["]|["']|)
        {_SECRET_KEY}
        (?P=key_quote)[ \t]* (?P<separator>[=:]) [ \t]*
    )
    (?:
        (?P<encoded>\\") (?P<encoded_body>(?:[^"\\\r\n]|\\{{4}}|\\{{3}}"|\\{{1,2}}[^"\\\r\n])*+) \\"
        | (?P<double>") (?P<double_body>(?:[^"\\\r\n]|\\[^\r\n])*+) "
        | (?P<single>') (?P<single_body>(?:[^'\\\r\n]|''|\\[^\r\n])*+) '
        | (?P<plain>(?:\$\{{[^}}\r\n]{{0,200}}\}}|[^\s"'\\,;}}])++)
    )
    """
)
_PLACEHOLDER = re.compile(r"\$\{[\w.-]+\}|\*\*\*")


def _mask_secret(match: re.Match[str]) -> str:
    for variant in ("encoded", "double", "single"):
        if quote := match[variant]:
            content = match[variant + "_body"]
            if _PLACEHOLDER.fullmatch(content):
                return match[0]
            return f"{match['key']}{quote}***{quote}"
    if _PLACEHOLDER.fullmatch(match["plain"]):
        return match[0]
    quote = match["key_quote"] if match["separator"] == ":" else ""
    if quote == "'":
        quote = ""
    return f"{match['key']}{quote}***{quote}"


def redact(value: str) -> str:
    """Mask URL passwords and values of secret-named keys; keep the rest of the line readable."""
    if value.lstrip().startswith(("{", "[", '"')):
        try:
            document = json.loads(value)
            masked = redact_json(document)
            return value if masked == document else json.dumps(masked)
        except (ValueError, RecursionError):
            pass
    return _SECRET_VALUE.sub(_mask_secret, _URL_USERINFO.sub(r"\1***@", value))


def redact_json(value: Any) -> Any:
    """Redact report values before serialization so evidence cannot alter its structure."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, (tuple, list)):
        return [redact_json(item) for item in value]
    if isinstance(value, dict):
        return {
            (redact(key) if isinstance(key, str) else key): (
                item if isinstance(item, str) and _PLACEHOLDER.fullmatch(item) else "***"
            )
            if isinstance(key, str) and re.fullmatch(_SECRET_KEY, key, re.IGNORECASE)
            else redact_json(item)
            for key, item in value.items()
        }
    return value
