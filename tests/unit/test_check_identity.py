"""Registered checks keep stable identities independently of wording and failures."""

import unittest
from pathlib import Path

from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.models import ValidationResult
from orchestrator.core.runner import run_validators
from tests.unit.test_core import StubValidator


class CheckIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_preserves_identity_on_success_failure_and_wrong_identity(self):
        validator = StubValidator(ValidationResult(validator_name="Renamed label"))
        validator.check_id = LogicalCheckId.REST_COMPATIBILITY
        result = (await run_validators((validator,), Path("."))).results[0]
        self.assertEqual(result.check_id, LogicalCheckId.REST_COMPATIBILITY)
        self.assertEqual(result.validator_name, "Renamed label")
        for outcome in (
            ValueError("Scanner failed"),
            ValidationResult(validator_name="Other", check_id=LogicalCheckId.API_VERSIONING),
        ):
            bad = StubValidator(outcome)
            bad.check_id = LogicalCheckId.REST_COMPATIBILITY
            result = (await run_validators((bad,), Path("."))).results[0]
            self.assertEqual(result.check_id, LogicalCheckId.REST_COMPATIBILITY)
            self.assertIsNotNone(result.failure_reason)

