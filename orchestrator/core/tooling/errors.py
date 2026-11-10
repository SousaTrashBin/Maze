"""Failures shared by all analyzer adapters."""


class ScanError(RuntimeError):
    """Safe public reason why the scanner could not complete trustworthy analysis."""
