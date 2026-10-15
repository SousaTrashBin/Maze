"""Stable Java 21 source facts through the real native extractor and pipeline."""

import json
import shutil
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.models import HttpReceiverKind
from orchestrator.core.tooling.java_helpers import JavaHelper
from orchestrator.core.tooling.toolchain import ROOT, run_tool
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import rules_fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import require_semgrep


def java21_subject(target, framework):
    for source in target.rglob("*.java"):
        source.unlink()
    sources = {
        "orders/src/main/java/sample/Payload.java": """package sample;
public record Payload(String value) {}
""",
        "orders/src/main/java/sample/Parent.java": """package sample;
public class Parent extends org.springframework.web.client.RestTemplate {
    String label(Object input) {
        return switch (input) {
            case Payload(String value) when !value.isEmpty() -> value;
            default -> "";
        };
    }
}
""",
        "orders/src/main/java/sample/Child.java": """package sample;
public class Child extends Parent {}
""",
        "orders/src/main/java/sample/Client.java": """package sample;
class Client {
    Child rest;
    String fetch(Object input) {
        if (input instanceof Payload(String value)) {
            for (int i = 0; i < 2; i++) {
                rest.getForObject("http://payments/api/items", String.class);
            }
        }
        return "";
    }
}
""",
    }
    annotations, mapping = (
        (
            "@org.springframework.web.bind.annotation.RestController\n"
            '@org.springframework.web.bind.annotation.RequestMapping("/api")',
            '@org.springframework.web.bind.annotation.GetMapping("/items")',
        )
        if framework == "spring"
        else ('@jakarta.ws.rs.Path("/api")', '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/items")')
    )
    sources["payments/src/main/java/Provider.java"] = f"""{annotations}
class Provider {{
    {mapping}
    public String read(Object input) {{
        return switch (input) {{
            case String value when !value.isEmpty() -> value;
            case null -> "";
            default -> "";
        }};
    }}
}}
"""
    for relative, text in sources.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (target / "payments/openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Payments", "version": "1"},
                "paths": {
                    "/api/items": {
                        "get": {
                            "responses": {
                                "200": {
                                    "description": "OK",
                                    "content": {"application/json": {"schema": {"type": "string"}}},
                                }
                            }
                        }
                    }
                },
            }
        )
    )


class Java21Tests(unittest.IsolatedAsyncioTestCase):
    async def test_finalized_patterns_preserve_facts_and_source_resolution(self):
        for framework in ("spring", "quarkus"):
            with self.subTest(framework=framework), microservices() as target:
                java21_subject(target, framework)
                facts = await extract_java(target, discover_services(target))
                self.assertFalse(any("could not parse" in c.detail for c in facts.coverage))
                payload = next(dto for dto in facts.dtos if dto.name == "sample.Payload")
                self.assertEqual(
                    [(field.name, field.type, field.line) for field in payload.fields],
                    [("value", "java.lang.String", 2)],
                )
                (call,) = facts.http_calls
                self.assertEqual(call.receiver, HttpReceiverKind.SUPPORTED)
                self.assertEqual(
                    (call.file, call.line, call.column),
                    ("orders/src/main/java/sample/Client.java", 7, 22),
                )
                self.assertEqual(call.arguments, ('"http://payments/api/items"', "String.class"))
                self.assertTrue(
                    any(r.type == "java.lang.String" and r.first == 7 for r in facts.responses)
                )
                self.assertTrue(
                    any(loop.line == 7 and loop.name == "getForObject" for loop in facts.loops)
                )
                (endpoint,) = facts.endpoints
                self.assertEqual((endpoint.service, endpoint.paths), ("payments", ("/api/items",)))
                self.assertEqual(endpoint.line, 4 if framework == "spring" else 3)
                self.assertFalse(endpoint.uncertain)
                # The original single-argument helper boundary uses the same grammar.
                direct = json.loads(await run_tool("javaparser", str(target / "orders")))
                self.assertFalse(any("problem" in dto for dto in direct["dtos"]))
                self.assertEqual(direct["http_calls"][0]["receiver"], "supported")

    async def test_malformed_and_preview_sources_remain_incomplete(self):
        for text in (
            "class Broken { void read( }",
            'class Preview { String read(String value) { return STR."hello \\{value}"; } }',
        ):
            with self.subTest(source=text), microservices() as target:
                for source in target.rglob("*.java"):
                    source.unlink()
                path = target / "orders/src/main/java/Invalid.java"
                path.write_text(text)
                facts = await extract_java(target, discover_services(target))
                (issue,) = facts.coverage
                self.assertEqual(issue.reason, CoverageReason.UNSUPPORTED)
                self.assertEqual(issue.file, path.relative_to(target).as_posix())
                self.assertIn("could not parse", issue.detail)
                self.assertFalse(facts.dtos)
                self.assertFalse(facts.http_calls)

    async def test_java21_preparation_survives_relocation_and_reuses_facts(self):
        require_semgrep()
        for framework in ("spring", "quarkus"):
            with self.subTest(framework=framework), microservices() as target:
                java21_subject(target, framework)
                prepared = await prepare(target, extraction_mode=ExtractionMode.NATIVE)
                self.assertIn(("orders", "payments"), prepared.model.edges)
                artifact = target.parent / "java21.json"
                prepared.save(artifact)
                relocated = target.parent / "relocated"
                shutil.copytree(target, relocated)
                restored = PreparedAnalysis.load(artifact, relocated)
                self.assertEqual(restored.model, prepared.model)
                with (
                    patch(
                        "orchestrator.core.tooling.semgrep._scan",
                        new=AsyncMock(side_effect=AssertionError("rescanned")),
                    ),
                    patch(
                        "orchestrator.core.java.extraction.run_tool",
                        new=AsyncMock(side_effect=AssertionError("reran extractor")),
                    ),
                ):
                    report = await analyze(restored, Pillar.LOGICAL)
                rest = next(
                    r
                    for r in report.analysis.results
                    if r.check_id == "contract.rest_compatibility"
                )
                self.assertFalse(rest.violations)
                self.assertFalse(rest.failure_reason)
                self.assertFalse(any("could not parse" in c.detail for c in rest.coverage))
                old_root = target.parent / "old-extractor"
                shutil.copytree(ROOT / "tools/java", old_root / "tools/java")
                factory = old_root / "tools/java/src/main/java/maze/facts/JavaParserFactory.java"
                factory.write_text(
                    factory.read_text().replace("LanguageLevel.JAVA_21", "LanguageLevel.JAVA_17")
                )
                original_sources = JavaHelper.sources
                with patch.object(
                    JavaHelper,
                    "sources",
                    lambda helper, root, sources=original_sources, copied_root=old_root: sources(
                        helper, copied_root
                    ),
                ):
                    old_fingerprint = rules_fingerprint()
                stale = replace(restored, rule_fingerprint=old_fingerprint)
                with self.assertRaisesRegex(ValueError, "Prepared rules changed"):
                    stale.verify()
