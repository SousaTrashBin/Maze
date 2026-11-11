"""Real source generation plus independently supplied scalar documentation."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.source import source_identity as fingerprint
from orchestrator.logical_analysis.contracts.provider_spec_drift import ProviderSpecDriftValidator
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class ProviderScalarDriftTests(unittest.IsolatedAsyncioTestCase):
    async def test_inventory_survives_unqualified_scalar_declarations(self):
        variants = ("no-media", "nonliteral-media", "status", "wrapper")
        for variant in variants:
            with (
                self.subTest(variant=variant),
                tempfile.TemporaryDirectory() as directory,
                patch.dict(os.environ, tool_environment()),
            ):
                target = Path(directory).resolve() / "source"
                self.subject(target)
                file = target / "producer/src/main/java/example/Resource.java"
                code = file.read_text()
                if variant == "no-media":
                    code = code.replace(', produces="application/json"', "")
                elif variant == "nonliteral-media":
                    code = code.replace('produces="application/json"', "produces=UNKNOWN")
                elif variant == "status":
                    code = code.replace(
                        "public String get()",
                        "@org.springframework.web.bind.annotation.ResponseStatus(org.springframework.http.HttpStatus.CREATED) public String get()",
                    )
                else:
                    code = code.replace(
                        'public String get() { return "value"; }',
                        "public org.springframework.http.ResponseEntity<String> get() { return null; }",
                    )
                file.write_text(code)
                spec_file = target / "producer/openapi.json"
                doc = json.loads(spec_file.read_text())
                doc["paths"] = {}
                spec_file.write_text(json.dumps(doc))
                if variant == "nonliteral-media":
                    # The real generator cannot interpret this expression; fail closed.
                    model = await captured_model(target)
                    self.assertTrue(model.ingestion_failures)
                    continue
                prepared = await captured_model(target)
                result = await ProviderSpecDriftValidator().validate(prepared)
                self.assertEqual(
                    [v.rule_id for v in result.violations],
                    ["maze:provider-contract-matches-source"],
                )

    async def test_quarkus_scalar_with_real_generation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            target = Path(directory).resolve() / "source"
            self.subject(target)
            file = target / "producer/src/main/java/example/Resource.java"
            file.write_text(
                file.read_text()
                .replace(
                    "@org.springframework.web.bind.annotation.RestController",
                    '@jakarta.ws.rs.Path("/")',
                )
                .replace(
                    '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")',
                    '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/items") @jakarta.ws.rs.Produces("application/json")',
                )
            )
            pom = target / "producer/pom.xml"
            pom.write_text(
                pom.read_text()
                .replace("org.springframework.boot", "io.quarkus")
                .replace("spring-boot-starter-web", "quarkus-rest-jackson")
            )
            config = target / "producer/src/main/resources/application.properties"
            config.write_text("quarkus.application.name=producer\n")
            prepared = await captured_model(target)
            result = await ProviderSpecDriftValidator().validate(prepared)
            self.assertEqual(len(result.violations), 1, result.coverage)
            self.assertEqual(
                result.violations[0].rule_id, "maze:provider-response-declaration-documented"
            )

    async def test_same_line_distinct_declarations_remain_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            target = Path(directory).resolve() / "source"
            self.subject(target)
            file = target / "producer/src/main/java/example/Resource.java"
            file.write_text("""package example;
@org.springframework.web.bind.annotation.RestController public class Resource {
@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json") public String one() {return "one";} @org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json") public String two() {return "two";}
}""")
            prepared = await captured_model(target)
            result = await ProviderSpecDriftValidator().validate(prepared)
            self.assertFalse(result.violations)
            self.assertTrue(any("unique" in c.detail for c in result.coverage))

    async def test_custom_mapper_abstains_without_losing_operation_inventory(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            target = Path(directory).resolve() / "source"
            self.subject(target)
            (target / "producer/src/main/java/example/Mapper.java").write_text(
                "package example; class Mapper { com.fasterxml.jackson.databind.ObjectMapper mapper; }"
            )
            prepared = await captured_model(target)
            result = await ProviderSpecDriftValidator().validate(prepared)
            self.assertFalse(result.violations)
            self.assertTrue(result.coverage)
            self.assertEqual(prepared.rest.endpoints[0].methods, ("GET",))

    async def test_wildcard_mapper_abstains(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            target = Path(directory).resolve() / "source"
            self.subject(target)
            (target / "producer/src/main/java/example/Mapper.java").write_text(
                "package example; import com.fasterxml.jackson.databind.*; class Mapper { ObjectMapper mapper; }"
            )
            prepared = await captured_model(target)
            self.assertIsNone(prepared.rest.endpoints[0].response_type)

    def subject(self, target):
        source = target / "producer/src/main/java/example"
        source.mkdir(parents=True)
        resources = target / "producer/src/main/resources"
        resources.mkdir(parents=True)
        (resources / "application.properties").write_text("spring.application.name=producer\n")
        (target / "producer/pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>producer</artifactId>"
            "<dependencies><dependency><groupId>org.springframework.boot</groupId>"
            "<artifactId>spring-boot-starter-web</artifactId><version>3.5.6</version>"
            "</dependency></dependencies></project>"
        )
        (source / "Resource.java").write_text("""package example;
@org.springframework.web.bind.annotation.RestController
public class Resource {
 static { if (System.nanoTime() != 0) throw new AssertionError("Target must not execute"); }
 @org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")
 public String get() { return "value"; }
}
""")
        (target / "producer/openapi.json").write_text(
            json.dumps(
                {
                    "openapi": "3.0.3",
                    "info": {"title": "Provider", "version": "1"},
                    "paths": {
                        "/items": {
                            "get": {
                                "responses": {
                                    "200": {
                                        "description": "OK",
                                        "content": {
                                            "application/json": {"schema": {"type": "integer"}}
                                        },
                                    }
                                }
                            }
                        }
                    },
                }
            )
        )

    async def test_qualified_real_generator_reports_scalar_documentation_drift(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            target = root / "source"
            self.subject(target)
            before = fingerprint(target)
            prepared = await captured_model(target)
            result = await ProviderSpecDriftValidator().validate(prepared)
            drift = [
                v
                for v in result.violations
                if v.rule_id == "maze:provider-response-declaration-documented"
            ]
            self.assertEqual(len(drift), 1)
            self.assertEqual(drift[0].severity.value, "WARNING")
            self.assertIn("GET /items", drift[0].issue)
            self.assertTrue(result.coverage)
            self.assertEqual(fingerprint(target), before)

    async def test_qualified_scalar_facts_survive_relocation_and_reuse(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            target = root / "source"
            self.subject(target)
            prepared = await captured_model(target)
            target.rename(root / "relocated")
            with (
                patch(
                    "orchestrator.core.contracts.generation.generate_autooas_batch",
                    side_effect=AssertionError("Reuse provider evidence"),
                ),
                patch(
                    "orchestrator.core.java.extraction.run_tool_batch",
                    side_effect=AssertionError("Reuse native facts"),
                ),
            ):
                result = await ProviderSpecDriftValidator().validate(prepared)
            self.assertEqual(
                len(
                    [
                        v
                        for v in result.violations
                        if v.rule_id == "maze:provider-response-declaration-documented"
                    ]
                ),
                1,
            )
