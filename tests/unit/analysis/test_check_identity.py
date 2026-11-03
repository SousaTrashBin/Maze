"""Registered checks keep stable identities independently of wording and failures."""

import unittest

from orchestrator.core.analysis.checks import LogicalCheckId, required_check_ids
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.results import LogicalScope, ValidationResult
from orchestrator.logical_analysis.registry import build_validators
from tests.support.models import application_model
from tests.support.validators import StubValidator


class CheckIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_preserves_identity_on_success_failure_and_wrong_identity(self):
        validator = StubValidator(ValidationResult(validator_name="Renamed label"))
        validator.check_id = LogicalCheckId.REST_COMPATIBILITY
        result = (await run_validators((validator,), application_model())).results[0]
        self.assertEqual(result.check_id, LogicalCheckId.REST_COMPATIBILITY)
        self.assertEqual(result.validator_name, "Renamed label")
        for outcome in (
            ValueError("Scanner failed"),
            ValidationResult(validator_name="Other", check_id=LogicalCheckId.API_VERSIONING),
        ):
            bad = StubValidator(outcome)
            bad.check_id = LogicalCheckId.REST_COMPATIBILITY
            result = (await run_validators((bad,), application_model())).results[0]
            self.assertEqual(result.check_id, LogicalCheckId.REST_COMPATIBILITY)
            self.assertIsNotNone(result.failure_reason)

    async def test_registry_contains_exactly_the_required_scope_inventory(self):
        for scope in LogicalScope:
            validators = build_validators(
                include_supporting_checks=scope is LogicalScope.CORE_AND_SUPPORTING_CHECKS
            )
            ids = [v.check_id for v in validators]
            self.assertEqual(len(ids), 12 if scope is LogicalScope.MICROSERVICE_CORE else 16)
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(set(ids), set(required_check_ids(scope)))
