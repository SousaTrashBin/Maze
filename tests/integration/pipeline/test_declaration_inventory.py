"""Real ingestion captures declaration facts once; optional checks use only the model."""

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.results import LogicalScope
from orchestrator.logical_analysis.infrastructure.declarations import (
    CiDeclarationValidator,
    GatewayDeclarationValidator,
)
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from tests.support.applications import code2dfd_subject


class DeclarationInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_capture_and_optional_inventory_are_model_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            code2dfd_subject(root)
            workflow = root / ".github/workflows/test.yaml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text(
                "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo SECRET_CANARY\n"
            )
            model = await build_application_model(root)
            self.assertFalse(model.ingestion_failures)
            self.assertIn(".github/workflows/test.yaml", model.source_hashes)
            shutil.rmtree(root)
            with patch.object(Path, "open", side_effect=AssertionError("target access")):
                core = await analyze(model, Pillar.LOGICAL)
                supporting = await analyze(model, Pillar.LOGICAL, include_supporting_checks=True)
                ci = await CiDeclarationValidator().validate(model)
                gateway = await GatewayDeclarationValidator().validate(model)
            assert core.analysis is not None and supporting.analysis is not None
            self.assertEqual(len(core.analysis.results), 13)
            self.assertEqual(len(supporting.analysis.results), 20)
            self.assertEqual(
                {r.check_id for r in supporting.analysis.results},
                required_check_ids(LogicalScope.CORE_AND_SUPPORTING_CHECKS),
            )
            self.assertEqual(
                {r.check_id: r for r in core.analysis.results},
                {
                    r.check_id: r
                    for r in supporting.analysis.results
                    if r.check_id in required_check_ids(LogicalScope.MICROSERVICE_CORE)
                },
            )
            self.assertTrue(ci.notes)
            self.assertFalse(ci.violations)
            self.assertEqual(len(gateway.violations), 1)
            self.assertNotIn("SECRET_CANARY", str(ci.to_dict()) + str(gateway.to_dict()))
            incomplete = await CiDeclarationValidator().validate(replace(model, declarations=()))
            self.assertIsNotNone(incomplete.skipped_reason)
