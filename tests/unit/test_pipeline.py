"""Policy tests cover real report identity, partial coverage, and fail-closed behavior."""

import unittest
from copy import deepcopy

from orchestrator.core.checks import LogicalCheckId, required_check_ids
from orchestrator.core.models import AnalysisReport, LogicalScope, ValidationResult
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy


class PipelinePolicyTests(unittest.TestCase):
    def test_incomplete_analysis_never_reports_complete_coverage(self) -> None:
        report = PillarReport(
            pillar=Pillar.LOGICAL,
            status=PillarStatus.INCOMPLETE,
            source_fingerprint="source",
            rule_fingerprint="rules",
            analysis=AnalysisReport(
                (
                    ValidationResult(
                        validator_name="Scanner",
                        failure_reason="Scanner unavailable",
                    ),
                )
            ),
        )
        serialized = report.to_dict()
        self.assertEqual(serialized["errors"], 1)
        self.assertFalse(serialized["coverage_complete"])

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
                analysis=AnalysisReport(
                    tuple(
                        ValidationResult(validator_name="Display label", check_id=check.value)
                        for check in sorted(required_check_ids(LogicalScope.MICROSERVICE_CORE))
                    ),
                    LogicalScope.MICROSERVICE_CORE,
                )
                if pillar is Pillar.LOGICAL
                else None,
            ).to_dict()
            for pillar in Pillar
        ]
        expected = {"orders": "abc"}
        for scope in (None, "microservice_smells", "smells_and_supporting_checks", "unknown"):
            changed = [reports[0] | {"logical_scope": scope}, *reports[1:]]
            with self.subTest(scope=scope):
                self.assertFalse(DecisionPolicy().evaluate(changed, expected).allowed)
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

        hidden_failure = deepcopy(reports)
        hidden_failure[0]["results"][0]["failure_reason"] = "Scanner unavailable"
        self.assertFalse(policy.evaluate(hidden_failure, expected).allowed)

    def test_inventory_requires_every_check_once_and_preserves_skip_policy(self):
        def reports(scope):
            analysis = AnalysisReport(
                tuple(
                    ValidationResult(validator_name="Check", check_id=check.value)
                    for check in sorted(required_check_ids(scope))
                ),
                scope,
            )
            return [
                PillarReport(
                    pillar=p,
                    status=PillarStatus.PASSED
                    if p is Pillar.LOGICAL
                    else PillarStatus.NOT_IMPLEMENTED,
                    source_fingerprint="source",
                    rule_fingerprint="rules",
                    analysis=analysis if p is Pillar.LOGICAL else None,
                ).to_dict()
                for p in Pillar
            ]

        policy = DecisionPolicy()
        expected = {"local": "local"}
        for scope in LogicalScope:
            clean = reports(scope)
            self.assertTrue(policy.evaluate(clean, expected).allowed)
            for kind in (
                "missing",
                "duplicate",
                "unknown",
                "no id",
                "legacy schema",
                "invalid skip",
            ):
                bad = deepcopy(clean)
                rows = bad[0]["results"]
                if kind == "missing":
                    rows.pop()
                elif kind == "duplicate":
                    rows[-1] = deepcopy(rows[0])
                elif kind == "unknown":
                    rows[0]["check_id"] = "contract.unknown"
                elif kind == "no id":
                    rows[0].pop("check_id")
                elif kind == "legacy schema":
                    bad[0]["schema_version"] = 1
                else:
                    rows[0]["status"] = "SKIPPED"
                with self.subTest(scope=scope, kind=kind):
                    rejected = policy.evaluate(bad, expected)
                    self.assertFalse(rejected.allowed)
                    self.assertNotIn(Pillar.LOGICAL, rejected.coverage)
            renamed = deepcopy(clean)
            renamed[0]["results"].reverse()
            for result in renamed[0]["results"]:
                result["validator_name"] = "Renamed human label"
            self.assertTrue(policy.evaluate(renamed, expected).allowed)
            skipped = deepcopy(clean)
            row = next(
                r for r in skipped[0]["results"] if r["check_id"] == LogicalCheckId.OPENAPI_DIFF
            )
            row.update(status="SKIPPED", skipped_reason="No baseline supplied.")
            skipped[0]["coverage_complete"] = False
            self.assertTrue(policy.evaluate(skipped, expected).allowed)
            self.assertFalse(
                DecisionPolicy(require_complete_coverage=True)
                .evaluate(skipped, expected)
                .allowed
            )
        core = reports(LogicalScope.MICROSERVICE_CORE)
        extended = reports(LogicalScope.CORE_AND_SUPPORTING_CHECKS)
        self.assertFalse(
            policy.evaluate(
                [
                    core[0] | {"logical_scope": LogicalScope.CORE_AND_SUPPORTING_CHECKS.value},
                    *core[1:],
                ],
                expected,
            ).allowed
        )
        self.assertFalse(
            policy.evaluate(
                [
                    extended[0] | {"logical_scope": LogicalScope.MICROSERVICE_CORE.value},
                    *extended[1:],
                ],
                expected,
            ).allowed
        )

