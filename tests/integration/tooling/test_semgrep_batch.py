"""Batched real scans retain the same rule-specific findings and identities."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.source import rule_path
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.semgrep import run_semgrep, run_semgrep_many
from orchestrator.pipeline.ingestion import RULES
from orchestrator.pipeline.ingestion import build_application_model as prepare
from tests.support.applications import autooas_subject, microservices
from tests.support.environment import tool_environment


class SemgrepBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_packages_named_like_layout_folders_are_scanned(self):
        endpoint = 'class C {{ String url = "http://127.0.0.{}:8080/x"; }}\n'
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            target = Path(temporary)
            files = {
                "shop/src/main/java/com/acme/build/Builds.java": True,
                "shop/src/main/java/com/acme/test/Probe.java": True,
                "shop/src/test/java/com/acme/ProbeTest.java": False,
                "shop/build/generated/Generated.java": False,
                "tests/Fixture.java": False,
            }
            for index, name in enumerate(files, 1):
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_text(endpoint.format(index))
            scan = await run_semgrep(target, rule_path(RULES[0]))
            found = {f.path.relative_to(target.resolve()).as_posix() for f in scan.findings}
            self.assertEqual(found, {name for name, kept in files.items() if kept})

    async def test_missing_or_malformed_skip_metadata_cannot_be_a_clean_scan(self):
        from orchestrator.core.tooling.semgrep import _scan_process

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            for paths in (None, {}, {"skipped": "unknown"}, {"skipped": [{}]}):
                with (
                    self.subTest(paths=paths),
                    patch(
                        "orchestrator.core.tooling.semgrep.capture",
                        return_value=(
                            0,
                            json.dumps({"results": [], "errors": [], "paths": paths}).encode(),
                        ),
                    ),
                    self.assertRaisesRegex(ScanError, "invalid scan coverage"),
                ):
                    await _scan_process(Path(temporary), (rule_path("infra-rules.yml"),))

    async def test_oversized_source_is_scanned_and_forced_size_skips_fail_closed(self):
        from orchestrator.core.capture import capture as capture_inputs
        from orchestrator.pipeline.cli import execute, parser

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, tool_environment()),
        ):
            root = Path(temporary)
            target = root / "source"
            target.mkdir()
            config = target / "Client.java"
            endpoint = 'class Client { String endpoint = "http://127.0.0.1:8080/orders"; }\n'
            config.write_text(endpoint)
            rules = tuple(rule_path(name) for name in RULES)
            original = await run_semgrep(target, rules[0])
            self.assertEqual(len(original.findings), 1)
            excluded = target / "src/test/Oversized.java"
            excluded.parent.mkdir(parents=True)
            excluded.write_text("/*" + "padding " * 150000 + "*/\n" + endpoint)
            self.assertEqual(await run_semgrep(target, rules[0]), original)

            config.write_bytes(excluded.read_bytes())
            captured = capture_inputs(target)
            self.assertIn("Client.java", captured.files)
            self.assertFalse(captured.coverage)
            self.assertGreater(config.stat().st_size, 1_000_000)
            large = await run_semgrep(target, rules[0])
            self.assertEqual(len(large.findings), 1)
            self.assertEqual(large.findings[0].line, 2)
            cache = ExtractionCache(target)
            await run_semgrep_many(target, rules, cache=cache)
            self.assertEqual(cache.scans[rules[0].name], large)

            from orchestrator.core.tooling.process import capture as real_capture

            async def force_size_skip(*command, **kwargs):
                limited = tuple(
                    "--max-target-bytes=1000000" if arg == "--max-target-bytes=0" else arg
                    for arg in command
                )
                return await real_capture(*limited, **kwargs)

            with patch("orchestrator.core.tooling.semgrep.capture", new=force_size_skip):
                with self.assertRaisesRegex(ScanError, "size limit.*incomplete"):
                    await run_semgrep(target, rules[0])
                cache = ExtractionCache(target)
                with self.assertRaisesRegex(ScanError, "size limit.*incomplete"):
                    await run_semgrep_many(target, rules, cache=cache)
                self.assertEqual(cache.scans, {})

            for policy in ("enforce", "report"):
                output = root / policy
                with patch("orchestrator.core.tooling.semgrep.capture", new=force_size_skip):
                    status = await execute(
                        parser().parse_args(
                            [
                                "run",
                                "--target",
                                str(target),
                                "--output",
                                str(output),
                                "--policy-mode",
                                policy,
                                "--no-color",
                            ]
                        )
                    )
                self.assertEqual(status, 1)
                report = json.loads((output / "report.json").read_text())
                self.assertFalse(report["analysis_complete"])
                self.assertFalse(report["decision"]["allowed"])
                self.assertTrue(report["decision"]["operational_failure"])
                self.assertEqual(
                    {p.name for p in output.iterdir()},
                    {"report.json", "report.txt", "summary.md"},
                )
            self.assertEqual(config.read_bytes(), captured.files["Client.java"])
            config.write_text(endpoint)
            self.assertEqual(await run_semgrep(target, rules[0]), original)

    async def test_target_ignore_files_cannot_hide_captured_infrastructure_facts(self):
        from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
            HardcodedEndpointsValidator,
        )
        from orchestrator.logical_analysis.infrastructure.shared_persistency import (
            SharedPersistencyValidator,
        )

        rules = tuple(rule_path(name) for name in RULES)
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            config = target / "orders/src/main/resources/application.properties"
            config.write_text(config.read_text() + "\napi.url=http://127.0.0.1:8080/orders\n")
            payments = target / "payments/src/main/resources/application.properties"
            payments.write_text(
                payments.read_text().replace("payments-db/payments", "orders-db/orders")
            )
            # Keep the existing MAZE-owned exclusion of test-only application code.
            test_source = target / "orders/src/test/java/Hidden.java"
            test_source.parent.mkdir(parents=True, exist_ok=True)
            test_source.write_text('class Hidden { String url = "http://127.0.0.9/test"; }')
            original = {rule.name: await run_semgrep(target, rule) for rule in rules}
            self.assertTrue(all(scan.findings for scan in original.values()))
            model_before = await prepare(target)
            self.assertTrue(model_before.hardcoded_endpoints)
            self.assertTrue(model_before.databases.references)

            (target / ".semgrepignore").write_text("*\n")
            (target / ".gitignore").write_text("*\n")
            (target / "orders/.semgrepignore").write_text("src/\n")
            for rule in rules:
                self.assertEqual(await run_semgrep(target, rule), original[rule.name])
            cache = ExtractionCache(target)
            await run_semgrep_many(target, rules, cache=cache)
            self.assertEqual(cache.scans, original)
            self.assertFalse(
                any(f.path == test_source for scan in cache.scans.values() for f in scan.findings)
            )

            model = await prepare(target)
            self.assertIn(".semgrepignore", model.source_files)
            self.assertIn("orders/.semgrepignore", model.source_files)
            self.assertEqual(model.hardcoded_endpoints, model_before.hardcoded_endpoints)
            self.assertEqual(model.databases, model_before.databases)
            checks = (HardcodedEndpointsValidator(), SharedPersistencyValidator())
            expected = tuple([await check.validate(model_before) for check in checks])
            shutil.rmtree(target)
            self.assertEqual(tuple([await check.validate(model) for check in checks]), expected)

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
            autooas_subject(root)
            preparations = []
            for workers in (1, 3):
                with patch.dict(
                    os.environ, {"MAZE_ANALYZER_WORKERS": str(workers), "MAZE_SEMGREP_JOBS": "1"}
                ):
                    preparations.append(await prepare(root))
            self.assertEqual(preparations[0], preparations[1])

    async def test_batch_matches_individual_scans_and_populates_cache(self):
        self.assertEqual(RULES, ("infra-rules.yml", "persistency-rules.yml"))
        rules = tuple(rule_path(name) for name in RULES)
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            separate = {rule.name: await run_semgrep(target, rule) for rule in rules}
            cache = ExtractionCache(target)
            await run_semgrep_many(target, rules, cache=cache)
            self.assertEqual(cache.scans, separate)
            for rule in rules:
                self.assertIs(await run_semgrep(target, rule, cache=cache), cache.scans[rule.name])
