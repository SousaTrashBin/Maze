"""Policy tests cover real report identity, partial coverage, and fail-closed behavior."""

import unittest
from copy import deepcopy

from orchestrator.core.models import AnalysisReport, ValidationResult
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy


class PipelinePolicyTests(unittest.TestCase):
    def test_policy_rejects_missing_duplicate_stale_and_incomplete_reports(self) -> None:
        reports = [
            PillarReport(
                pillar=pillar,
                status=PillarStatus.PASSED
                if pillar is Pillar.LOGICAL
                else PillarStatus.NOT_IMPLEMENTED,
                source_fingerprint="source",
                rule_fingerprint="rules",
                sample="orders",
                source_revision="abc",
                analysis=AnalysisReport((ValidationResult(validator_name="API"),))
                if pillar is Pillar.LOGICAL
                else None,
            ).to_dict()
            for pillar in Pillar
        ]
        expected = {"orders": "abc"}
        policy = DecisionPolicy()
        decision = policy.evaluate(reports, expected)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.coverage, (Pillar.LOGICAL,))
        for name, changed in (
            ("missing", reports[:-1]),
            ("duplicate", [*reports, reports[0]]),
            ("wrong source", [reports[0] | {"source_revision": "old"}, *reports[1:]]),
            ("wrong preparation", [reports[0] | {"source_fingerprint": "other"}, *reports[1:]]),
            ("incomplete", [reports[0] | {"status": "INCOMPLETE"}, *reports[1:]]),
            ("failed", [reports[0] | {"errors": 1}, *reports[1:]]),
        ):
            with self.subTest(name=name):
                self.assertFalse(policy.evaluate(changed, expected).allowed)
        self.assertFalse(policy.evaluate(reports, expected, {"prepare": "failure"}).allowed)
        strict = DecisionPolicy(frozenset(Pillar))
        self.assertFalse(strict.evaluate(reports, expected).allowed)
        full = DecisionPolicy(require_complete_coverage=True)
        self.assertTrue(full.evaluate(reports, expected).allowed)
        partial = deepcopy(reports)
        partial[0]["coverage_complete"] = False
        self.assertFalse(full.evaluate(partial, expected).allowed)
        forged = deepcopy(reports)
        forged[0]["results"][0]["coverage"] = [{"reason": "UNSUPPORTED"}]
        self.assertFalse(full.evaluate(forged, expected).allowed)
        malformed = deepcopy(reports)
        malformed[0]["results"][0]["status"] = "INCOMPLETE"
        self.assertFalse(policy.evaluate(malformed, expected).allowed)
