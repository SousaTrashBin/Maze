"""Fact ownership policy shared by native and staged analysis."""

from enum import StrEnum


class ExtractionMode(StrEnum):
    RESEARCH = "research"
    NATIVE = "native"
