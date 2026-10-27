"""Independent real-parser controls for explicit synchronous Spring contracts."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import require_semgrep, tool_environment


def operation(*, request="integer", response="integer", alternatives=False):
    content = {"application/json": {"schema": {"type": response}}}
    if alternatives:
        content["application/problem+json"] = {"schema": {"type": "integer"}}
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": request}}},
        },
        "responses": {"200": {"description": "OK", "content": content}},
    }


class ProgrammaticContractTests(unittest.IsolatedAsyncioTestCase):
    def subject(self, root, statements, paths):
        for name in ("orders", "payments"):
            directory = root / name
            java = directory / "src/main/java/example"
            java.mkdir(parents=True)
            (directory / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                f"<artifactId>{name}</artifactId><version>1</version><dependencies>"
                "<dependency><groupId>org.springframework.boot</groupId>"
                "<artifactId>spring-boot-starter-web</artifactId><version>3.4.0</version>"
                "</dependency></dependencies></project>"
            )
        (root / "orders/src/main/java/example/Caller.java").write_text(
            "package example;\n"
            "import org.springframework.web.client.RestTemplate;\n"
            "import org.springframework.http.HttpEntity;\n"
            "import org.springframework.http.HttpHeaders;\n"
            "import org.springframework.http.HttpMethod;\n"
            "import org.springframework.http.MediaType;\n"
            "import java.util.List;\n"
            "class Caller {\n"
            "  RestTemplate rest;\n"
            "  void send(HttpMethod method, MediaType media) {\n" + statements + "\n  }\n"
            "  void customize(HttpHeaders headers) { throw new AssertionError(); }\n"
            "}\n"
        )
        (root / "payments/openapi.json").write_text(
            json.dumps(
                {
                    "openapi": "3.0.3",
                    "info": {"title": "Payments", "version": "1"},
                    "paths": paths,
                }
            )
        )

    async def observe(self, root):
        cache = ExtractionCache(root, extraction_mode=ExtractionMode.NATIVE)
        cache.generate_providers = False
        context = AnalysisContext(cache)
        facts = await context.rest()
        result = await RestCompatibilityValidator().validate_context(context)
        return facts, result

    async def test_http_entity_unwraps_body_and_literal_json_media(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            self.subject(
                root,
                """    HttpHeaders headers = new HttpHeaders();
    headers.setContentType(MediaType.APPLICATION_JSON);
    HttpEntity<Double> entity = new HttpEntity<>(Double.valueOf(1.5), headers);
    rest.postForObject("http://payments/items", entity, Integer.class);
    rest.postForObject("http://payments/compatible", entity, Integer.class);""",
                {
                    "/items": {"post": operation(request="integer")},
                    "/compatible": {"post": operation(request="number")},
                },
            )
            facts, result = await self.observe(root)
            self.assertEqual(len(facts.operations), 2)
            for call in facts.operations:
                self.assertEqual(call.request_type, "java.lang.Double")
                self.assertTrue(call.request_present)
                self.assertEqual(call.request_media, ("application/json",))
            self.assertEqual(
                [v.rule_id for v in result.violations], ["maze:rest-request-compatible"]
            )
            self.assertIn("Request: POST /items", result.violations[0].details)
            self.assertEqual(list(root.rglob("*.class")), [])

    async def test_exchange_checks_method_request_response_and_relocation(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            self.subject(
                root,
                """    HttpHeaders headers = new HttpHeaders();
    headers.setContentType(MediaType.APPLICATION_JSON);
    headers.setAccept(List.of(MediaType.APPLICATION_JSON));
    HttpEntity<Integer> entity = new HttpEntity<>(Integer.valueOf(1), headers);
    rest.exchange("http://payments/items", HttpMethod.POST, entity, Integer.class);
    rest.exchange("http://payments/compatible", HttpMethod.POST, entity, Integer.class);
    rest.exchange("http://payments/missing", HttpMethod.POST, entity, Integer.class);
    HttpHeaders brokenHeaders = new HttpHeaders();
    brokenHeaders.setContentType(MediaType.APPLICATION_JSON);
    rest.exchange("http://payments/request", HttpMethod.POST,
        new HttpEntity<>(Double.valueOf(1.5), brokenHeaders), Integer.class);""",
                {
                    "/items": {"post": operation(response="string")},
                    "/compatible": {"post": operation()},
                    "/request": {"post": operation()},
                },
            )
            facts, result = await self.observe(root)
            self.assertEqual(len(facts.operations), 4)
            self.assertTrue(all(call.method == "POST" for call in facts.operations))
            self.assertTrue(all(call.call_name == "exchange" for call in facts.operations))
            self.assertEqual(
                [call.request_type for call in facts.operations],
                ["java.lang.Integer"] * 3 + ["java.lang.Double"],
            )
            self.assertTrue(
                all(call.response_type == "java.lang.Integer" for call in facts.operations)
            )
            self.assertCountEqual(
                [v.rule_id for v in result.violations],
                [
                    "maze:rest-response-compatible",
                    "maze:rest-route-declared",
                    "maze:rest-request-compatible",
                ],
            )
            prepared = await prepare(
                root, extraction_mode=ExtractionMode.NATIVE, generate_providers=False
            )
            bundle = base / "prepared"
            prepared.save(bundle)
            relocated = base / "relocated"
            shutil.copytree(root, relocated)
            loaded = PreparedAnalysis.load(bundle, relocated)
            self.assertEqual(loaded.model.rest.operations, facts.operations)
            self.assertEqual(loaded.model.edges, (("orders", "payments"),))
            self.assertEqual(loaded.model.calls, prepared.model.calls)
            restored = await RestCompatibilityValidator().validate_context(
                loaded.analysis_context()
            )
            self.assertCountEqual(
                [(v.rule_id, v.issue) for v in restored.violations],
                [(v.rule_id, v.issue) for v in result.violations],
            )

    async def test_literal_accept_selects_response_representation(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            self.subject(
                root,
                """    HttpHeaders headers = new HttpHeaders();
    headers.setContentType(MediaType.APPLICATION_JSON);
    headers.setAccept(List.of(MediaType.APPLICATION_JSON));
    HttpEntity<Integer> entity = new HttpEntity<>(Integer.valueOf(1), headers);
    rest.postForObject("http://payments/items", entity, Integer.class);""",
                {"/items": {"post": operation(response="string", alternatives=True)}},
            )
            _, result = await self.observe(root)
            self.assertEqual(
                [v.rule_id for v in result.violations], ["maze:rest-response-compatible"]
            )
            self.assertIn("application/json", result.violations[0].issue)
            prepared = await prepare(
                root, extraction_mode=ExtractionMode.NATIVE, generate_providers=False
            )
            artifact = base / "prepared.json"
            prepared.save(artifact)
            self.assertEqual(
                PreparedAnalysis.load(artifact, root).model.rest.operations[0].response_media,
                ("application/json",),
            )
            document = json.loads(artifact.read_text())
            document["rest_operations"][0]["response_media"] = "application/json"
            artifact.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, "response media"):
                PreparedAnalysis.load(artifact, root)

    async def test_dynamic_headers_methods_and_wildcards_abstain(self):
        require_semgrep()
        cases = (
            (
                "mutation",
                "headers.setContentType(media); headers.setAccept(List.of(media));",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "escape",
                "customize(headers);",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "conditional",
                "if (method != null) headers.setContentType(media);",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "alias",
                "HttpHeaders alias = headers; alias.setContentType(media);",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "wildcard",
                "headers.setContentType(MediaType.ALL); headers.setAccept(List.of(MediaType.ALL));",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "dynamic-method",
                "",
                'rest.exchange("http://payments/items", method, entity, Integer.class);',
            ),
            (
                "dynamic-url-suffix",
                "String id = method.toString();",
                'rest.exchange("http://payments/items/" + id, HttpMethod.POST, entity, Integer.class);',
            ),
        )
        for name, modification, call in cases:
            with (
                self.subTest(name=name),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                self.subject(
                    root,
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    "    headers.setContentType(MediaType.APPLICATION_JSON);\n"
                    "    headers.setAccept(List.of(MediaType.APPLICATION_JSON));\n"
                    f"    {modification}\n"
                    "    HttpEntity<Double> entity = new HttpEntity<>(Double.valueOf(1.5), headers);\n"
                    f"    {call}",
                    {"/items": {"post": operation(response="string", alternatives=True)}},
                )
                _, result = await self.observe(root)
                self.assertFalse(result.violations, [v.issue for v in result.violations])
                self.assertTrue(result.coverage)

    async def test_unrelated_receiver_cannot_acquire_exchange_contract(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            self.subject(
                root,
                """    class Helper {
      Integer exchange(String url, HttpMethod method, Object body, Class<Integer> response) {
        throw new AssertionError("Target must not execute");
      }
    }
    Helper helper = new Helper();
    helper.exchange("http://payments/items", HttpMethod.POST, null, Integer.class);""",
                {"/items": {"post": operation(response="string")}},
            )
            facts, result = await self.observe(root)
            self.assertEqual(facts.operations, ())
            self.assertFalse(result.violations)

    async def test_accept_alternatives_and_unavailable_media_remain_unknown(self):
        require_semgrep()
        for name, selection in (
            ("absent", ""),
            (
                "alternatives",
                "headers.setAccept(List.of(MediaType.APPLICATION_JSON, MediaType.APPLICATION_PROBLEM_JSON));",
            ),
            ("unavailable", "headers.setAccept(List.of(MediaType.APPLICATION_XML));"),
            ("wildcard", "headers.setAccept(List.of(MediaType.ALL));"),
            ("quality", 'headers.set("Accept", "application/json;q=0");'),
        ):
            with (
                self.subTest(name=name),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                self.subject(
                    root,
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    "    headers.setContentType(MediaType.APPLICATION_JSON);\n"
                    f"    {selection}\n"
                    "    HttpEntity<Integer> entity = new HttpEntity<>(Integer.valueOf(1), headers);\n"
                    '    rest.postForObject("http://payments/items", entity, Integer.class);',
                    {"/items": {"post": operation(response="string", alternatives=True)}},
                )
                _, result = await self.observe(root)
                self.assertFalse(result.violations, [v.issue for v in result.violations])
                self.assertTrue(any("response" in c.detail.lower() for c in result.coverage))

    async def test_package_like_variables_do_not_prove_framework_method_or_media(self):
        require_semgrep()
        declarations = """
class SelectedMedia { org.springframework.http.MediaType APPLICATION_JSON; }
class SelectedMethod { org.springframework.http.HttpMethod POST; }
class HttpNames { SelectedMedia MediaType; SelectedMethod HttpMethod; }
class SpringNames { HttpNames http; }
class PackageNames { SpringNames springframework; }
"""
        for name, setup, call in (
            (
                "media",
                "headers.setContentType(org.springframework.http.MediaType.APPLICATION_JSON);",
                'rest.postForObject("http://payments/items", entity, Integer.class);',
            ),
            (
                "method",
                "headers.setContentType(MediaType.APPLICATION_JSON);",
                'rest.exchange("http://payments/missing", org.springframework.http.HttpMethod.POST, entity, Integer.class);',
            ),
        ):
            with (
                self.subTest(name=name),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                self.subject(
                    root,
                    "    PackageNames org = new PackageNames();\n"
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    f"    {setup}\n"
                    "    HttpEntity<Double> entity = new HttpEntity<>(Double.valueOf(1.5), headers);\n"
                    f"    {call}",
                    {"/items": {"post": operation(alternatives=True)}},
                )
                source = root / "orders/src/main/java/example/Caller.java"
                source.write_text(source.read_text() + declarations)
                facts, result = await self.observe(root)
                self.assertFalse(result.violations, [v.issue for v in result.violations])
                if name == "method":
                    self.assertEqual(facts.operations, ())

    async def test_lookalike_entity_constructor_retains_unknown_body_media(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            self.subject(
                root,
                """    class HttpEntity<T> {
      HttpEntity(T body, HttpHeaders headers) {}
    }
    HttpHeaders headers = new HttpHeaders();
    headers.setContentType(MediaType.APPLICATION_JSON);
    HttpEntity<Double> entity = new HttpEntity<>(Double.valueOf(1.5), headers);
    rest.postForObject("http://payments/items", entity, Integer.class);""",
                {"/items": {"post": operation(alternatives=True)}},
            )
            facts, result = await self.observe(root)
            self.assertEqual(len(facts.operations), 1)
            self.assertIsNone(facts.operations[0].request_media)
            self.assertFalse(result.violations, [v.issue for v in result.violations])

    async def test_explicit_json_header_does_not_prove_raw_array_serialization(self):
        require_semgrep()
        for java_type, payload, schema in (
            ("byte[]", "new byte[]{123, 125}", {"type": "object", "properties": {}}),
            ("char[]", "new char[]{'o', 'k'}", {"type": "string"}),
        ):
            with (
                self.subTest(java_type=java_type),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                documented = operation()
                documented["requestBody"]["content"]["application/json"]["schema"] = schema
                self.subject(
                    root,
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    "    headers.setContentType(MediaType.APPLICATION_JSON);\n"
                    f"    HttpEntity<{java_type}> entity = new HttpEntity<>({payload}, headers);\n"
                    '    rest.postForObject("http://payments/items", entity, Integer.class);',
                    {"/items": {"post": documented}},
                )
                facts, result = await self.observe(root)
                self.assertEqual(facts.operations[0].request_type, java_type)
                self.assertEqual(facts.operations[0].request_media, ("application/json",))
                self.assertFalse(result.violations, [v.issue for v in result.violations])
                self.assertTrue(
                    any("serialization" in gap.detail for gap in result.coverage),
                    result.coverage,
                )

    async def test_known_client_customization_withholds_converter_dependent_facts(self):
        require_semgrep()
        for name, initialization, customization, receiver in (
            (
                "converter-selection",
                "",
                "rest.setMessageConverters(List.of(new IntegerBodyConverter()));",
                "rest",
            ),
            ("converter-mutation", "", "rest.getMessageConverters().clear();", "rest"),
            (
                "interceptor-mutation",
                "",
                "rest.getInterceptors().add((request, body, next) -> "
                "next.execute(request, new byte[]{49}));",
                "rest",
            ),
            ("client-escape", "", "customizeRest(rest);", "rest"),
            (
                "custom-constructor",
                "RestTemplate selected = new RestTemplate(List.of(new IntegerBodyConverter()));",
                "",
                "selected",
            ),
        ):
            with (
                self.subTest(name=name),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                self.subject(
                    root,
                    f"    {initialization}\n    {customization}\n"
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    "    headers.setContentType(MediaType.APPLICATION_JSON);\n"
                    "    headers.setAccept(List.of(MediaType.APPLICATION_JSON));\n"
                    "    HttpEntity<Double> entity = new HttpEntity<>(Double.valueOf(1.5), headers);\n"
                    f'    {receiver}.postForObject("http://payments/items", entity, Integer.class);\n'
                    f'    {receiver}.postForObject("http://payments/missing", entity, Integer.class);\n'
                    "    RestTemplate independent = new RestTemplate();\n"
                    '    independent.postForObject("http://payments/independent", entity, Integer.class);',
                    {
                        "/items": {"post": operation(response="string")},
                        "/independent": {"post": operation()},
                    },
                )
                source = root / "orders/src/main/java/example/Caller.java"
                source.write_text(
                    source.read_text().replace(
                        "  void customize(HttpHeaders headers)",
                        "  void customizeRest(RestTemplate client) { client.getMessageConverters().clear(); }\n"
                        "  void customize(HttpHeaders headers)",
                    )
                    + """
class IntegerBodyConverter extends org.springframework.http.converter.AbstractHttpMessageConverter<Double> {
 IntegerBodyConverter() { super(MediaType.APPLICATION_JSON); }
 protected boolean supports(Class<?> kind) { return kind == Double.class; }
 protected Double readInternal(Class<? extends Double> kind,
     org.springframework.http.HttpInputMessage message) { return 1.0; }
 protected void writeInternal(Double body, org.springframework.http.HttpOutputMessage message)
     throws java.io.IOException { message.getBody().write(49); }
}
"""
                )
                facts, result = await self.observe(root)
                self.assertEqual(len(facts.operations), 3)
                selected = [c for c in facts.operations if c.path != "/independent"]
                self.assertTrue(all(c.destination == "payments" for c in selected))
                self.assertTrue(all(c.request_present is None for c in selected))
                self.assertTrue(all(c.request_media is None for c in selected))
                self.assertTrue(all(c.response_media is None for c in selected))
                self.assertCountEqual(
                    [
                        (v.rule_id, next(d for d in v.details if d.startswith("Request:")))
                        for v in result.violations
                    ],
                    [
                        ("maze:rest-route-declared", "Request: POST /missing"),
                        ("maze:rest-request-compatible", "Request: POST /independent"),
                    ],
                )
                self.assertTrue(any("customization" in g.detail.lower() for g in result.coverage))

    async def test_empty_accept_retains_unknown_selection_without_losing_request_media(self):
        require_semgrep()
        for accept in ("", " "):
            with (
                self.subTest(accept=accept),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                self.subject(
                    root,
                    "    HttpHeaders headers = new HttpHeaders();\n"
                    "    headers.setContentType(MediaType.APPLICATION_JSON);\n"
                    f'    headers.set("Accept", "{accept}");\n'
                    "    HttpEntity<Integer> entity = new HttpEntity<>(Integer.valueOf(1), headers);\n"
                    '    rest.postForObject("http://payments/items", entity, Integer.class);',
                    {"/items": {"post": operation(response="string", alternatives=True)}},
                )
                facts, result = await self.observe(root)
                self.assertEqual(facts.operations[0].request_media, ("application/json",))
                self.assertIsNone(facts.operations[0].response_media)
                self.assertFalse(result.violations, [v.issue for v in result.violations])
                self.assertTrue(result.coverage)
