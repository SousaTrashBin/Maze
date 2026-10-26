"""Unsupported consumers survive portable preparation and strict policy."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.capabilities import CapabilityStatus
from orchestrator.core.coverage import CoverageReason
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment


class UnsupportedSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_jsx_tsx_consumers_remain_unknown_after_relocation_and_strict_gate(self):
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
            prepared = await prepare(
                source, extraction_mode=ExtractionMode.NATIVE, changes=("provider/package.json",)
            )
            self.assertEqual(set(prepared.affected), {s.name for s in prepared.services})
            unsupported = [
                c for c in prepared.model.rest.capabilities if c.service.startswith("react_")
            ]
            self.assertTrue(unsupported)
            self.assertTrue(all(c.status is CapabilityStatus.UNSUPPORTED for c in unsupported))
            gaps = [
                g
                for g in prepared.model.rest.coverage
                if g.reason is CoverageReason.UNSUPPORTED_SOURCE
            ]
            self.assertEqual({g.file for g in gaps}, {"react_js/client.jsx", "react_ts/client.tsx"})
            artifact = root / "prepared.json"
            prepared.save(artifact)
            relocated = root / "relocated"
            shutil.copytree(source, relocated)
            restored = PreparedAnalysis.load(artifact, relocated)
            self.assertEqual(restored.model.rest.capabilities, prepared.model.rest.capabilities)
            report = await analyze(restored, Pillar.LOGICAL)
            data = report.to_dict()
            self.assertFalse(data["coverage_complete"])
            reports = (
                data,
                (await analyze(restored, Pillar.SECURITY)).to_dict(),
                (await analyze(restored, Pillar.ENERGY)).to_dict(),
            )
            decision = DecisionPolicy().evaluate(reports, {"local": "local"})
            self.assertTrue(decision.allowed, decision.reasons)
            strict = DecisionPolicy(require_complete_coverage=True).evaluate(
                reports, {"local": "local"}
            )
            self.assertFalse(strict.allowed)
            self.assertTrue(any("coverage" in r.lower() for r in strict.reasons))
