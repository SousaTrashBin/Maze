"""Staged OpenAPI generation and bundle consumption in separate CLI processes."""

import json
import subprocess
import sys
import unittest

from tests.support.applications import compile_provider, microservices
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class OpenApiCliTests(unittest.TestCase):
    def test_prepare_generates_and_analyze_consumes_the_modular_bundle(self):
        with microservices() as target:
            manifest = compile_provider(target, "spring")
            (target / "orders/src/main/java/PaymentsClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface PaymentsClient { @GetMapping("/removed") Integer price(); }'
            )
            bundle = target.parent / "prepared"
            report = target.parent / "logical"
            preparation = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "prepare",
                    "--target",
                    str(target),
                    "--generate-openapi",
                    str(manifest),
                    "--contract-source",
                    "generated",
                    "--output",
                    str(bundle),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(preparation.returncode, 0, preparation.stdout + preparation.stderr)
            self.assertTrue((bundle / "contracts.json").is_file())
            self.assertFalse((bundle / "prepared.json").exists())
            analysis = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "analyze",
                    "--target",
                    str(target),
                    "--prepared",
                    str(bundle),
                    "--pillar",
                    "logical",
                    "--output",
                    str(report),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(analysis.returncode, 1, analysis.stdout + analysis.stderr)
            data = json.loads((report / "report.json").read_text())
            rest = next(
                r for r in data["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            self.assertTrue(any("/removed" in v["issue"] for v in rest["violations"]))
            self.assertTrue(data["preparation_fingerprint"])
            self.assertFalse(data["coverage_complete"])
