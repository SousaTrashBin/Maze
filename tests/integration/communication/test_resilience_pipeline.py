"""Supported retained fixtures reach the normal model-only core check."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.logical_analysis.infrastructure.client_resilience import ClientResilienceValidator
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import PROJECT_ROOT


class ResiliencePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_absent_present_unknown_and_custom_transport_through_ingestion(self):
        for case, count in (
            ("spring-unprotected", 1),
            ("spring-timeout", 0),
            ("spring-breaker", 0),
            ("spring-unknown", 0),
            ("quarkus-unprotected", 1),
            ("quarkus-breaker", 0),
            ("spring-customized", 0),
        ):
            with (
                self.subTest(case=case),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary) / "source"
                shutil.copytree(PROJECT_ROOT / "tests/fixtures/labeled/resilience" / case, root)
                model = await captured_model(root, deployment_context=root / "deployment.json")
                self.assertFalse(model.extraction_failure)
                self.assertTrue(model.resilience)
                shutil.rmtree(root)
                result = await ClientResilienceValidator().validate(model)
                self.assertEqual(count, len(result.violations))
                if "unknown" in case or "customized" in case:
                    self.assertTrue(result.coverage)
                self.assertFalse(result.errors)
