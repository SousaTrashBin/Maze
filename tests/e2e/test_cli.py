"""Launch the public CLI in a fresh process, using real scanners and fixture files."""

import subprocess
import sys
import unittest
from pathlib import Path

import yaml

from tests.support import BASELINE, PROJECT_ROOT, microservices, require_semgrep, tool_environment


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_semgrep()

    def run_cli(self, target: Path, *, debug: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "main.py"),
                "--target",
                str(target),
                "--all",
                "--baseline",
                str(BASELINE),
                "--no-color",
                *(["--debug"] if debug else []),
            ],
            # Running elsewhere checks that rules/imports don't depend on the shell's CWD.
            cwd=target,
            env=tool_environment(),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_clean_repository_passes_all_analysis_groups(self) -> None:
        with microservices() as target:
            result = self.run_cli(target)
            debug_result = self.run_cli(target, debug=True)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn("[PASSED]", output)
        self.assertNotIn("[COVERAGE", output)
        self.assertNotIn("[SKIPPED]", output)
        self.assertIn("Summary: 0 error(s), 0 warning(s).", output)
        self.assertIn("Validation passed for the selected checks.", output)
        self.assertNotIn("[INCOMPLETE]", output)
        self.assertNotIn("\033[", output)
        self.assertNotIn("TestOnly.java", output)
        debug_output = debug_result.stdout + debug_result.stderr
        self.assertEqual(debug_result.returncode, result.returncode, debug_output)
        self.assertEqual(debug_result.stdout.count("[PASSED]"), 14, debug_output)
        self.assertIn("[COVERAGE] 1 extracted call(s)", debug_output)
        self.assertIn("[SKIPPED] Contract Analysis: gRPC Compatibility", debug_output)
        self.assertNotIn("\033[", debug_output)

    def test_broken_repository_reports_cross_service_errors_and_fails_ci(self) -> None:
        with microservices() as target:
            controller = target / "orders/src/main/java/OrdersController.java"
            controller.write_text(
                controller.read_text().replace("/api/v1/orders", "/orders").replace("@Valid ", "")
            )
            (target / "inventory/src/main/java/Inventory.java").write_text(
                '@FeignClient(name = "orders")\ninterface Inventory {}\n'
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
        expected_failures = (
            "Contract Analysis: No API Versioning",
            "Contract Analysis: JSON Body Validation Annotations",
            "Graph Analysis: Cyclic Dependency",
            "Infrastructure Analysis: Shared Persistency Analysis",
            "Contract Analysis: OpenAPI Contract Diff",
        )
        for validator in expected_failures:
            self.assertIn(validator, output)
        self.assertNotIn("[COVERAGE", output)
        self.assertNotIn("[PASSED]", output)
        self.assertIn("[ERROR]", output)
        self.assertIn("OpenAPI compatibility: api path removed without deprecation", output)
        self.assertIn("Summary: 5 error(s), 0 warning(s).", output)
        self.assertIn("Validation failed", output)
        self.assertNotIn("[INCOMPLETE]", output)
        self.assertNotIn("\033[", output)
