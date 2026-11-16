"""Owned unsupported sources cannot masquerade as inapplicable analysis."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capabilities import CapabilityStatus, extraction_capabilities
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import Service


class SourceCapabilityTests(unittest.TestCase):
    def test_jsx_tsx_and_existing_script_sources_retain_owned_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for extension, language in (
                ("jsx", "JavaScript"),
                ("tsx", "TypeScript"),
                ("ts", "TypeScript"),
                ("mjs", "JavaScript"),
            ):
                with self.subTest(extension=extension):
                    service = target / extension
                    service.mkdir()
                    (service / f"client.{extension}").write_text('fetch("http://provider/items");')
                    capabilities, coverage = extraction_capabilities(
                        target, (Service(extension, extension),)
                    )
                    self.assertTrue(capabilities)
                    self.assertTrue(
                        all(c.status is CapabilityStatus.UNSUPPORTED for c in capabilities)
                    )
                    self.assertEqual(len(coverage), 1)
                    self.assertEqual(coverage[0].file, f"{extension}/client.{extension}")
                    self.assertIs(coverage[0].reason, CoverageReason.UNSUPPORTED_SOURCE)
                    self.assertIn(language, coverage[0].detail)

    def test_mixed_sources_keep_java_evidence_and_ignore_generated_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "mixed").mkdir()
            (target / "mixed/Client.java").write_text("class Client {}")
            (target / "mixed/client.tsx").write_text('fetch("http://provider/items");')
            (target / "config").mkdir()
            (target / "config/application.yaml").write_text("spring: {}\n")
            for ignored in ("target", "node_modules", ".generated", "tests"):
                (target / "config" / ignored).mkdir()
                (target / "config" / ignored / "client.jsx").write_text("ignored")
            capabilities, coverage = extraction_capabilities(
                target, (Service("mixed", "mixed"), Service("config", "config"))
            )
            self.assertTrue(
                all(
                    c.status is CapabilityStatus.BOUNDED
                    for c in capabilities
                    if c.service == "mixed"
                )
            )
            self.assertTrue(
                all(
                    c.status is CapabilityStatus.NOT_APPLICABLE
                    for c in capabilities
                    if c.service == "config"
                )
            )
            self.assertEqual([c.file for c in coverage], ["mixed/client.tsx"])

    def test_captured_paths_preserve_capabilities_without_rediscovery(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            files = {
                "mixed/Client.java": "class Client {}",
                "mixed/client.tsx": "fetch('/items')",
                "proxy/nginx.conf": "proxy_pass http://mixed;",
                "proxy/ordinary.conf": "events {}",
                "config/tests/ignored.py": "pass",
            }
            for name, content in files.items():
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            services = tuple(Service(name, name) for name in ("mixed", "proxy", "config"))
            expected = extraction_capabilities(target, services)
            with patch.object(Path, "rglob", side_effect=AssertionError("Use captured paths")):
                actual = extraction_capabilities(target, services, source_files=files)
            self.assertEqual(actual, expected)
