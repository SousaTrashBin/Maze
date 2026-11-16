"""Failures shared by all analyzer adapters."""


class ScanError(RuntimeError):
    """Safe public reason why the scanner could not complete trustworthy analysis."""


def failure_reason(stage: str, exc: Exception) -> str:
    """Publish only the error type; other messages may quote configuration credentials."""
    reason = f"{stage} failed ({type(exc).__name__})"
    return f"{reason}: {exc}" if isinstance(exc, ScanError) else reason + "."
