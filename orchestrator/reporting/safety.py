"""Display untrusted source/tool text without executing terminal controls."""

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
