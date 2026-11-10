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
        core = (
            LogicalCheckId.HARDCODED_ENDPOINTS,
            LogicalCheckId.CLIENT_RESILIENCE,
            LogicalCheckId.SHARED_PERSISTENCY,
            LogicalCheckId.SHARED_LIBRARIES,
            LogicalCheckId.API_VERSIONING,
            LogicalCheckId.GRPC_COMPATIBILITY,
            LogicalCheckId.OPENAPI_DIFF,
            LogicalCheckId.PROVIDER_SPEC_DRIFT,
            LogicalCheckId.REST_COMPATIBILITY,
            LogicalCheckId.CYCLIC_DEPENDENCY,
            LogicalCheckId.MESSAGE_CHAINS,
            LogicalCheckId.HUBLIKE_DEPENDENCY,
            LogicalCheckId.CHATTY_CALLS,
        )
        supporting = (
            LogicalCheckId.OPENAPI_TOOLING,
            LogicalCheckId.PROTOBUF_DECLARATIONS,
            LogicalCheckId.JSON_VALIDATION,
            LogicalCheckId.CONTROLLER_LAYERING,
            LogicalCheckId.CI_DECLARATIONS,
            LogicalCheckId.GATEWAY_DECLARATIONS,
            LogicalCheckId.HEALTH_DECLARATIONS,
            LogicalCheckId.SERVICE_SIZE,
        )
        for scope in LogicalScope:
            validators = build_validators(
                include_supporting_checks=scope is LogicalScope.CORE_AND_SUPPORTING_CHECKS
            )
            ids = [v.check_id for v in validators]
            self.assertEqual(len(ids), 13 if scope is LogicalScope.MICROSERVICE_CORE else 21)
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(set(ids), set(required_check_ids(scope)))
            expected = (
                core
                if scope is LogicalScope.MICROSERVICE_CORE
                else core[:9] + supporting + core[9:]
            )
            self.assertEqual(tuple(ids), expected)
            by_id = {v.check_id: v for v in validators}
            self.assertEqual(by_id[LogicalCheckId.MESSAGE_CHAINS].chain_length, 4)
            self.assertEqual(by_id[LogicalCheckId.HUBLIKE_DEPENDENCY].degree_threshold, 5)

    def test_registry_rejects_removed_group_selection(self):
        with self.assertRaises(TypeError):
            build_validators(groups=frozenset())

    def test_registry_preserves_explicit_thresholds_and_validation(self):
        for supporting in (False, True):
            for chain, hub in ((2, 1), (7, 9)):
                with self.subTest(supporting=supporting, chain=chain, hub=hub):
                    validators = build_validators(
                        chain_length=chain, hub_degree=hub, include_supporting_checks=supporting
                    )
                    by_id = {v.check_id: v for v in validators}
                    self.assertEqual(by_id[LogicalCheckId.MESSAGE_CHAINS].chain_length, chain)
                    self.assertEqual(by_id[LogicalCheckId.HUBLIKE_DEPENDENCY].degree_threshold, hub)
                    self.assertEqual(
                        set(by_id),
                        required_check_ids(
                            LogicalScope.CORE_AND_SUPPORTING_CHECKS
                            if supporting
                            else LogicalScope.MICROSERVICE_CORE
                        ),
                    )
        for chain, hub, message in (
            (1, 5, "chain_length must be >= 2"),
            (4, 0, "hub_degree must be >= 1"),
        ):
            with self.subTest(chain=chain, hub=hub):
                with self.assertRaisesRegex(ValueError, message):
                    build_validators(chain_length=chain, hub_degree=hub)
