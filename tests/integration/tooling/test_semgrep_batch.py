"""Batched real scans retain the same rule-specific findings and identities."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.source import rule_path
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.semgrep import run_semgrep, run_semgrep_many
from orchestrator.pipeline.preparation.coordinator import prepare
from tests.support.applications import autooas_subject, microservices
from tests.support.environment import tool_environment


class SemgrepBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_batch_cannot_publish_partial_scans(self):
        with (
            microservices() as target,
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, tool_environment()),
        ):
            invalid = Path(directory) / "invalid.yml"
            invalid.write_text(
                "rules:\n- id: invalid-pattern\n  languages: [java]\n  message: invalid\n  severity: ERROR\n  pattern: 'x = ('\n"
            )
            cache = ExtractionCache(target)
            with self.assertRaises(ScanError):
                await run_semgrep_many(target, (rule_path("infra-rules.yml"), invalid), cache=cache)
            self.assertEqual(cache.scans, {})

    async def test_parallel_preparation_retains_exact_model_and_artifact_identity(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve() / "source"
            manifest = autooas_subject(root)
            preparations = []
            for workers in (1, 3):
                with patch.dict(
                    os.environ, {"MAZE_ANALYZER_WORKERS": str(workers), "MAZE_SEMGREP_JOBS": "1"}
                ):
                    preparations.append(
                        await prepare(
                            root,
                            generation_manifest=manifest,
                            extraction_mode=ExtractionMode.NATIVE,
                        )
                    )
            self.assertEqual(preparations[0].model, preparations[1].model)
            self.assertEqual(
                preparations[0].preparation_fingerprint, preparations[1].preparation_fingerprint
            )

    async def test_batch_matches_individual_scans_and_populates_cache(self):
        rules = tuple(
            rule_path(name)
            for name in ("infra-rules.yml", "persistency-rules.yml", "graph-rules.yml")
        )
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            separate = {rule.name: await run_semgrep(target, rule) for rule in rules}
            cache = ExtractionCache(target)
            with extraction_scope(cache):
                await run_semgrep_many(target, rules, cache=cache)
                self.assertEqual(cache.scans, separate)
                for rule in rules:
                    self.assertIs(
                        await run_semgrep(target, rule, cache=cache), cache.scans[rule.name]
                    )
