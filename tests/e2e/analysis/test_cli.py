"""Native CLI compatibility controls; research defaults have separate real-engine cases."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

from tests.support.applications import microservices
from tests.support.environment import require_semgrep, tool_environment
from tests.support.paths import BASELINE, PROJECT_ROOT


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_semgrep()

    def test_both_clis_use_shared_diagnostics_for_usage_and_pipeline_failures(self) -> None:
        with microservices() as target:
            commands = (
                ([str(PROJECT_ROOT / "main.py"), "--unknown-option"], 2, "cli.arguments"),
                (["-m", "orchestrator.pipeline", "unknown-stage"], 2, "cli.arguments"),
                (
                    [
                        "-m",
                        "orchestrator.pipeline",
                        "prepare",
                        "--target",
                        str(target),
                        "--changed-files",
                        str(target / "missing-changes.txt"),
                        "--output",
                        str(target.parent / "unused-preparation.json"),
                    ],
                    1,
                    "pipeline.incomplete",
                ),
            )
            for arguments, exit_code, rule in commands:
                with self.subTest(rule=rule, arguments=arguments):
                    result = subprocess.run(
                        [sys.executable, *arguments],
                        cwd=PROJECT_ROOT,
                        env=tool_environment(),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    self.assertIn("error: ", result.stderr)
                    self.assertIn(f"  rule: {rule}", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertNotIn("\033[", result.stderr)

    def run_cli(
        self, target: Path, *, debug: bool = False, supporting: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "main.py"),
                "--target",
                str(target),
                "--all",
                "--extraction-mode",
                "native",
                *(["--include-supporting-checks"] if supporting else []),
                "--baseline",
                str(BASELINE),
                "--no-color",
                *(["--view", "debug"] if debug else []),
            ],
            # Running elsewhere checks that rules/imports don't depend on the shell's CWD.
            cwd=target,
            env=tool_environment(),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_view_selection_keeps_public_cli_and_pipeline_outcomes_and_json(self) -> None:
        with microservices() as target:
            (target / "orders/src/main/java/PaymentsClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/missing") Integer fetch(); }'
            )
            (target / "payments/openapi.yaml").write_text(
                "openapi: 3.0.3\ninfo: {title: Payments, version: 1.0.0}\npaths: {}\n"
            )
            for view in ("overview", "detailed", "debug"):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(PROJECT_ROOT / "main.py"),
                        "--target",
                        str(target),
                        "--all",
                        "--extraction-mode",
                        "native",
                        "--view",
                        view,
                        "--no-color",
                    ],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("Request: GET /missing", result.stdout)
                if view == "overview":
                    self.assertNotIn("Skipped:", result.stdout)
                else:
                    self.assertIn("Skipped:", result.stdout)
                if view != "overview":
                    self.assertIn("does not declare REST path /missing", result.stdout)
                if view == "debug":
                    self.assertIn("passed  ", result.stdout)
            reports = target.parent / "views"
            run = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "run",
                    "--extraction-mode",
                    "native",
                    "--target",
                    str(target),
                    "--output",
                    str(reports),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
            self.assertIn("Request: GET /missing", run.stdout)
            self.assertIn("security: NOT_IMPLEMENTED", run.stdout)
            self.assertIn("energy: NOT_IMPLEMENTED", run.stdout)
            original = json.loads((reports / "logical/report.json").read_text())
            for view in ("overview", "detailed", "debug"):
                directory = target.parent / view
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "orchestrator.pipeline",
                        "analyze",
                        "--target",
                        str(target),
                        "--prepared",
                        str(reports / "prepared"),
                        "--pillar",
                        "logical",
                        "--output",
                        str(directory),
                        "--view",
                        view,
                    ],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(json.loads((directory / "report.json").read_text()), original)
                self.assertEqual(
                    (directory / "report.txt").read_text().strip(), result.stdout.strip()
                )

    def test_clean_repository_passes_all_analysis_groups(self) -> None:
        with microservices() as target:
            result = self.run_cli(target)
            debug_result = self.run_cli(target, debug=True)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn("passed  ", output)
        self.assertNotIn("coverage:", output)
        self.assertNotIn("skipped  ", output)
        self.assertIn("0 findings (0 errors, 0 warnings, 0 informational)", output)
        self.assertIn("Analysis passed", output)
        self.assertNotIn("incomplete  ", output)
        self.assertNotIn("\033[", output)
        self.assertNotIn("TestOnly.java", output)
        debug_output = debug_result.stdout + debug_result.stderr
        self.assertEqual(debug_result.returncode, result.returncode, debug_output)
        self.assertEqual(debug_result.stdout.count("passed  "), 14, debug_output)
        self.assertIn("  1 extracted call(s)", debug_output)
        self.assertIn("skipped  Contract Analysis: gRPC Compatibility", debug_output)
        self.assertNotIn("\033[", debug_output)

    def test_default_scope_checks_compatibility_and_excludes_local_validation(self) -> None:
        with microservices() as target:
            controller = target / "orders/src/main/java/OrdersController.java"
            controller.write_text(controller.read_text().replace("@Valid ", ""))
            default = self.run_cli(target, debug=True, supporting=False)
            extended = self.run_cli(target)
        self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
        self.assertEqual(default.stdout.count("passed  "), 10)
        self.assertNotIn("JSON Body Validation Annotations", default.stdout)
        self.assertIn("OpenAPI Contract Diff", default.stdout)
        self.assertIn("REST consumer compatibility", default.stdout)
        self.assertEqual(extended.returncode, 0, extended.stdout + extended.stderr)
        self.assertIn(
            "JSON body without declared cascaded validation", " ".join(extended.stdout.split())
        )
        self.assertIn("(0 errors, 1 warning, 0 informational)", extended.stdout)
        self.assertIn("warning:", extended.stdout)

    def test_default_scope_detects_removed_producer_route(self) -> None:
        with microservices() as target:
            (target / "orders/src/main/java/PaymentsClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/removed") Integer fetch(); }'
            )
            (target / "payments/openapi.yaml").write_text(
                "openapi: 3.0.3\ninfo: {title: Payments, version: 1.0.0}\npaths: {}\n"
            )
            result = self.run_cli(target, supporting=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Rule: maze:rest-route-declared", result.stdout)
        self.assertNotIn("Coverage limit:", result.stdout)
        self.assertIn("Request: GET /removed", result.stdout)
        self.assertNotIn("JSON Body Validation Annotations", result.stdout)

    def test_staged_run_includes_core_compatibility_without_optional_flag(self) -> None:
        with microservices() as target:
            (target / "payments/src/main/resources/application.properties").write_text(
                "spring.application.name=payments\nspring.datasource.url=jdbc:postgresql://orders-db/orders\n"
            )
            output = target.parent / "reports"
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "run",
                    "--extraction-mode",
                    "native",
                    "--target",
                    str(target),
                    "--output",
                    str(output),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((output / "logical/report.json").read_text())
            decision = json.loads((output / "decision/unified.json").read_text())
            expected = target.parent / "expected.json"
            expected.write_text(json.dumps({report["sample"]: report["source_revision"]}))
            command = [
                sys.executable,
                "-m",
                "orchestrator.pipeline",
                "gate",
                "--input",
                str(output),
                "--expected",
                str(expected),
                "--output",
                str(target.parent / "imported-gate"),
            ]
            accepted = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            report["results"][0]["violations"].append(
                dict(
                    severity="ERROR",
                    file="Client.java",
                    line_number=1,
                    line_content="",
                    issue="Hidden error in imported artifact",
                )
            )
            (output / "logical/report.json").write_text(json.dumps(report))
            rejected = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(rejected.returncode, 1, rejected.stdout + rejected.stderr)
            self.assertIn("Invalid report", rejected.stdout)
        self.assertEqual(report["logical_scope"], "microservice_core")
        names = {check["validator_name"] for check in report["results"]}
        self.assertIn("REST consumer compatibility", names)
        self.assertIn("Contract Analysis: gRPC Compatibility", names)
        self.assertIn("Contract Analysis: OpenAPI Contract Diff", names)
        self.assertNotIn("Contract Analysis: JSON Body Validation Annotations", names)
        self.assertTrue(decision["decision"]["allowed"])
        self.assertEqual(report["errors"], 0)
        self.assertEqual(report["warnings"], 1)
        shared = next(
            check for check in report["results"] if check["check_id"] == "infra.shared_persistency"
        )
        self.assertEqual(shared["status"], "WARNINGS")

    def test_structural_smells_warn_without_blocking_compatible_contracts(self) -> None:
        with microservices() as target:
            controller = target / "orders/src/main/java/OrdersController.java"
            controller.write_text(
                controller.read_text().replace("/api/v1/orders", "/orders").replace("@Valid ", "")
            )
            (target / "inventory/src/main/java/Inventory.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="orders") interface Inventory {}'
            )
            (target / "payments/src/main/resources/application.properties").write_text(
                "spring.application.name=payments\nspring.datasource.url=jdbc:postgresql://orders-db/orders\n"
            )
            result = self.run_cli(target)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("(0 errors, 4 warnings, 0 informational)", result.stdout)
        self.assertNotIn("error:", result.stdout)

    def test_broken_repository_reports_cross_service_errors_and_fails_ci(self) -> None:
        with microservices() as target:
            controller = target / "orders/src/main/java/OrdersController.java"
            controller.write_text(
                controller.read_text().replace("/api/v1/orders", "/orders").replace("@Valid ", "")
            )
            (target / "inventory/src/main/java/Inventory.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name = "orders")\ninterface Inventory {}\n'
            )
            (target / "payments/src/main/resources/application.properties").write_text(
                "spring.application.name=payments\nspring.datasource.url=jdbc:postgresql://orders-db/orders\n"
            )
            path = target / "orders/src/main/resources/openapi.yaml"
            spec = yaml.safe_load(path.read_text())
            spec["paths"] = {}
            path.write_text(yaml.safe_dump(spec))
            result = self.run_cli(target)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        expected_rules = (
            "maze:api-version-routing",
            "maze:json-body-validation-declared",
            "maze:service-dependencies-acyclic",
            "maze:database-owned-by-service",
            "maze:oasdiff-api-path-removed-without-deprecation",
        )
        for rule in expected_rules:
            self.assertIn(rule, output)
        self.assertNotIn("coverage:", output)
        self.assertNotIn("passed  ", output)
        self.assertIn("error:", output)
        self.assertIn("updated API contract removes POST /api/v1/orders", " ".join(output.split()))
        self.assertNotIn("api-path-removed-without-deprecation:", output)
        self.assertIn("(1 error, 4 warnings, 0 informational)", output)
        self.assertIn("Analysis failed", output)
        self.assertNotIn("incomplete  ", output)
        self.assertNotIn("\033[", output)
