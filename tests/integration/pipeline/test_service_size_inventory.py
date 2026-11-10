"""Relative size candidates consume one complete owned Java model, without target access."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.logical_analysis.infrastructure.service_size import ServiceSizeValidator
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar


class ServiceSizeInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_population_and_optional_check_are_model_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            for name, fields in (("small", 1), ("large", 10)):
                source = root / name / "src/main/java/App.java"
                source.parent.mkdir(parents=True)
                source.write_text(
                    f"package {name};\n@org.springframework.boot.autoconfigure.SpringBootApplication\nclass App {{\n"
                    + "".join(f" int value{i};\n" for i in range(fields))
                    + "}\n"
                )
                (root / name / "pom.xml").write_text(
                    f"<project><artifactId>{name}</artifactId><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>"
                )
            model = await build_application_model(root)
            self.assertFalse(model.ingestion_failures)
            self.assertEqual(
                {f.service: (f.code_lines, f.source_files) for f in model.service_sizes},
                {"small": (5, 1), "large": (14, 1)},
            )
            self.assertFalse(list(root.rglob("*.class")))
            frontend = root / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text('{"name":"frontend"}')
            (frontend / "index.js").write_text("export const application = true;")
            incomplete = await build_application_model(root)
            self.assertTrue(
                any(
                    f.service == "frontend" and f.code_lines is None
                    for f in incomplete.service_sizes
                )
            )
            shutil.rmtree(root)
            with patch.object(Path, "open", side_effect=AssertionError("target access")):
                result = await ServiceSizeValidator().validate(model)
                abstained = await ServiceSizeValidator().validate(incomplete)
                core = await analyze(model, Pillar.LOGICAL)
                supporting = await analyze(model, Pillar.LOGICAL, include_supporting_checks=True)
            self.assertEqual(len(result.violations), 1)
            self.assertFalse(abstained.violations)
            self.assertTrue(abstained.coverage)
            self.assertIn("mega-service smell candidate: large", result.violations[0].issue)
            self.assertIn("total code lines=19", str(result.to_dict()))
            assert core.analysis is not None and supporting.analysis is not None
            self.assertEqual(len(core.analysis.results), 13)
            self.assertEqual(len(supporting.analysis.results), 21)
            ids = {r.check_id for r in core.analysis.results}
            self.assertEqual(
                core.analysis.results,
                tuple(r for r in supporting.analysis.results if r.check_id in ids),
            )
