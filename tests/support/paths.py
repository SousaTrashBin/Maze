"""Repository and fixture roots independent of test package depth."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = PROJECT_ROOT / "tests/fixtures"
BASELINE = FIXTURES / "openapi/baseline"
