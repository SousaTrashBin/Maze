"""Policy tests cover real report identity, partial coverage, and fail-closed behavior."""

import unittest
from copy import deepcopy

from orchestrator.core.analysis.checks import LogicalCheckId, required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import (
    AnalysisReport,
    LogicalScope,
    Severity,
    ValidationResult,
    Violation,
)
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy


class PipelinePolicyTests(unittest.TestCase):
    def test_imported_findings_and_summaries_must_agree(self):
        analysis = AnalysisReport(
            tuple(
                ValidationResult(validator_name="Check", check_id=c.value)
                for c in sorted(required_check_ids(LogicalScope.MICROSERVICE_CORE))
            ),
            LogicalScope.MICROSERVICE_CORE,
        )
        clean = [
            PillarReport(
                pillar=p,
                status=PillarStatus.PASSED if p is Pillar.LOGICAL else PillarStatus.NOT_IMPLEMENTED,
                source_fingerprint="source",
                rule_fingerprint="rules",
                analysis=analysis if p is Pillar.LOGICAL else None,
                analysis_settings=LogicalAnalysisSettings() if p is Pillar.LOGICAL else None,
            ).to_dict()
            for p in Pillar
        ]
        finding = Violation(
            severity=Severity.ERROR,
            file="Client.java",
            line_number=1,
            line_content="",
            issue="Removed route",
            rule_id="maze:rest-route-declared",
        ).to_dict()
        policy = DecisionPolicy()
        expected = {"local": "local"}
        self.assertTrue(policy.evaluate(clean, expected).allowed)
        for mutation in (
            "hidden error",
            "hidden warning",
            "count",
            "bool count",
            "severity",
            "skip with finding",
            "failed clean",
            "negative count",
        ):
            bad = deepcopy(clean)
            report, row = bad[0], bad[0]["results"][0]
            if mutation in {"hidden error", "hidden warning", "severity", "skip with finding"}:
                row["violations"] = [deepcopy(finding)]
                row["violations_count"] = 1
                if mutation == "hidden warning":
                    row["violations"][0]["severity"] = "WARNING"
                elif mutation == "severity":
                    row["violations"][0]["severity"] = "unknown"
                elif mutation == "skip with finding":
                    row.update(status="SKIPPED", skipped_reason="No baseline")
                    report["coverage_complete"] = False
            elif mutation == "count":
                row["violations_count"] = 1
            elif mutation == "bool count":
                report["errors"] = False
            elif mutation == "negative count":
                report["warnings"] = -1
            else:
                report["status"] = "FAILED"
            with self.subTest(mutation=mutation):
                decision = policy.evaluate(bad, expected)
                self.assertFalse(decision.allowed)
                self.assertNotIn(Pillar.LOGICAL, decision.coverage)
                self.assertTrue(any("Invalid report" in r for r in decision.reasons))
        warning = deepcopy(clean)
        row = warning[0]["results"][0]
        row.update(
            status="WARNINGS", violations_count=1, violations=[finding | {"severity": "WARNING"}]
        )
        warning[0]["warnings"] = 1
        self.assertTrue(policy.evaluate(warning, expected).allowed)
        for legacy in (None, "rest.missing_route", "maze:Invalid_Key"):
            bad = deepcopy(warning)
            bad[0]["results"][0]["violations"][0]["rule_id"] = legacy
            self.assertFalse(policy.evaluate(bad, expected).allowed)
        old_schema = deepcopy(clean)
        old_schema[0]["schema_version"] = 3
        self.assertFalse(policy.evaluate(old_schema, expected).allowed)
        error = deepcopy(warning)
        error[0].update(status="FAILED", errors=1, warnings=0)
        error[0]["results"][0].update(status="FAILED", violations=[finding])
        decision = policy.evaluate(error, expected)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ("local/logical: FAILED",))
        incomplete = deepcopy(clean)
        incomplete[0].update(status="INCOMPLETE", errors=1, coverage_complete=False)
        incomplete[0]["results"][0].update(status="INCOMPLETE", failure_reason="Scanner failed")
        self.assertEqual(
            policy.evaluate(incomplete, expected).reasons, ("local/logical: INCOMPLETE",)
        )
        for value in (False, 0, -1, "0"):
            unavailable = deepcopy(clean)
            unavailable[1]["warnings"] = value
            self.assertFalse(policy.evaluate(unavailable, expected).allowed)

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
                analysis_settings=LogicalAnalysisSettings() if pillar is Pillar.LOGICAL else None,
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
            (
                "different contract selection",
                [reports[0] | {"preparation_fingerprint": "other"}, *reports[1:]],
            ),
            (
                "malformed preparation identity",
                [reports[0] | {"preparation_fingerprint": 42}, *reports[1:]],
            ),
            ("incomplete", [reports[0] | {"status": "INCOMPLETE"}, *reports[1:]]),
            ("malformed context", [reports[0] | {"deployment_context_name": "prod"}, *reports[1:]]),
            (
                "different context",
                [
                    reports[0]
                    | {
                        "deployment_context_name": "prod",
                        "deployment_context_fingerprint": "a" * 64,
                        "preparation_fingerprint": "context",
                    },
                    *reports[1:],
                ],
            ),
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
                    analysis_settings=LogicalAnalysisSettings(scope=scope)
                    if p is Pillar.LOGICAL
                    else None,
                ).to_dict()
                for p in Pillar
            ]

        policy = DecisionPolicy()
        expected = {"local": "local"}
        for scope in LogicalScope:
            settings = LogicalAnalysisSettings(scope=scope)
            policy = DecisionPolicy(expected_settings=settings)
            clean = reports(scope)
            self.assertTrue(policy.evaluate(clean, expected).allowed)
            for kind in (
                "missing",
                "missing drift",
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
                elif kind == "missing drift":
                    rows[:] = [
                        r for r in rows if r["check_id"] != LogicalCheckId.PROVIDER_SPEC_DRIFT
                    ]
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
                DecisionPolicy(require_complete_coverage=True, expected_settings=settings)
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

    def test_settings_must_match_independent_plan_and_recorded_scope(self):
        settings = LogicalAnalysisSettings(chain_length=7, hub_degree=9)
        reports = [
            PillarReport(
                pillar=pillar,
                status=PillarStatus.PASSED
                if pillar is Pillar.LOGICAL
                else PillarStatus.NOT_IMPLEMENTED,
                source_fingerprint="source",
                rule_fingerprint="rules",
                analysis=AnalysisReport(
                    tuple(
                        ValidationResult(validator_name="Check", check_id=check.value)
                        for check in sorted(required_check_ids(settings.scope))
                    ),
                    settings.scope,
                )
                if pillar is Pillar.LOGICAL
                else None,
                analysis_settings=settings if pillar is Pillar.LOGICAL else None,
            ).to_dict()
            for pillar in Pillar
        ]
        expected = {"local": "local"}
        policy = DecisionPolicy(expected_settings=settings)
        self.assertTrue(policy.evaluate(reports, expected).allowed)
        self.assertFalse(DecisionPolicy().evaluate(reports, expected).allowed)
        for mutation in (
            "missing",
            "fingerprint",
            "changed threshold",
            "scope",
            "bool",
            "version",
            "extra",
        ):
            bad = deepcopy(reports)
            config = bad[0]["analysis_settings"]
            if mutation == "missing":
                bad[0].pop("analysis_settings")
            elif mutation == "fingerprint":
                bad[0]["settings_fingerprint"] = "other"
            elif mutation == "changed threshold":
                config["hub_degree"] = 10
                bad[0]["settings_fingerprint"] = LogicalAnalysisSettings.from_dict(
                    config
                ).fingerprint
            elif mutation == "scope":
                bad[0]["logical_scope"] = LogicalScope.CORE_AND_SUPPORTING_CHECKS.value
            elif mutation == "bool":
                config["chain_length"] = True
            elif mutation == "version":
                config["schema_version"] = True
            else:
                config["unknown"] = 1
            with self.subTest(mutation=mutation):
                decision = policy.evaluate(bad, expected)
                self.assertFalse(decision.allowed)
                self.assertNotIn(Pillar.LOGICAL, decision.coverage)
        bad = deepcopy(reports)
        bad[1]["analysis_settings"] = settings.to_dict()
        self.assertFalse(policy.evaluate(bad, expected).allowed)

    def test_settings_reject_invalid_thresholds_and_have_stable_identity(self):
        for field, values in (
            ("chain_length", (True, 1, 4.0, "4")),
            ("hub_degree", (False, 0, 5.0, "5")),
        ):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    LogicalAnalysisSettings.from_dict(
                        LogicalAnalysisSettings().to_dict() | {field: value}
                    )
        settings = LogicalAnalysisSettings()
        reordered = dict(reversed(list(settings.to_dict().items())))
        self.assertEqual(
            LogicalAnalysisSettings.from_dict(reordered).fingerprint, settings.fingerprint
        )
        self.assertNotEqual(
            LogicalAnalysisSettings(chain_length=5).fingerprint, settings.fingerprint
        )
