"""Unsupported consumers retain coverage after source removal and under strict policy."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capabilities import CapabilityStatus
from orchestrator.core.coverage import CoverageReason
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.environment import tool_environment


class UnsupportedSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_jsx_tsx_consumers_remain_unknown_after_source_removal_and_strict_gate(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            source = root / "source"
            for name, extension in (("react_js", "jsx"), ("react_ts", "tsx")):
                service = source / name
                service.mkdir(parents=True)
                (service / "package.json").write_text(json.dumps({"name": name}))
                (service / f"client.{extension}").write_text('fetch("http://provider/items");')
            provider = source / "provider"
            provider.mkdir()
            (provider / "package.json").write_text('{"name":"provider"}')
            model = await build_application_model(source)
            unsupported = [c for c in model.rest.capabilities if c.service.startswith("react_")]
            self.assertTrue(unsupported)
            self.assertTrue(all(c.status is CapabilityStatus.UNSUPPORTED for c in unsupported))
            gaps = [g for g in model.rest.coverage if g.reason is CoverageReason.UNSUPPORTED_SOURCE]
            self.assertEqual({g.file for g in gaps}, {"react_js/client.jsx", "react_ts/client.tsx"})
            shutil.rmtree(source)
            self.assertTrue(model.rest.capabilities)
            report = await analyze(model, Pillar.LOGICAL)
            data = report.to_dict()
            self.assertFalse(data["coverage_complete"])
            reports = (
                report,
                await analyze(model, Pillar.SECURITY),
                await analyze(model, Pillar.ENERGY),
            )
            decision = DecisionPolicy().evaluate(reports)
            self.assertTrue(decision.allowed, decision.reasons)
            strict = DecisionPolicy(require_complete_coverage=True).evaluate(reports)
            self.assertFalse(strict.allowed)
            self.assertTrue(any("coverage" in r.lower() for r in strict.reasons))
