"""Source-only generator gaps reuse the invocation's Maven evidence."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.basis import source_limitations
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.maven import projects


class SourceLimitationTests(unittest.TestCase):
    def test_cached_projects_preserve_generator_gap_without_rediscovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><artifactId>app</artifactId><dependencies><dependency>"
                "<groupId>io.quarkiverse.openapi.generator</groupId>"
                "<artifactId>quarkus-openapi-generator-server</artifactId>"
                "</dependency></dependencies></project>"
            )
            expected = source_limitations(root)
            self.assertEqual(len(expected), 1)
            cache = ExtractionCache(root)
            tuple(projects(root, cache=cache))
            with patch.object(Path, "rglob", side_effect=AssertionError("Use cached projects")):
                self.assertEqual(source_limitations(root, cache=cache), expected)
