"""Failures shared by all analyzer adapters."""


class ScanError(RuntimeError):
    """The scanner could not complete a trustworthy analysis."""
