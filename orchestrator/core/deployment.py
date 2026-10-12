"""Typed static destination classification."""

from enum import StrEnum


class DestinationKind(StrEnum):
    INTERNAL = "internal"
    EXTERNAL = "external"
    UNKNOWN = "unknown"
