"""Receiver evidence prevents local helpers and shadowing from inventing HTTP calls."""

import os
import shutil
import unittest
from dataclasses import replace
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.capabilities import CapabilityStatus, extraction_capabilities
from orchestrator.core.communication.http import (
    extract_rest,
    rest_facts,
    verify_destinations,
    with_java_facts,
)
from orchestrator.core.communication.topology import call_graph
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java, source_witness_facts
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.logical_analysis.graph.chatty_calls import ChattyCallsValidator
from orchestrator.pipeline.ingestion import build_application_model as prepare
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class HttpReceiverTests(unittest.IsolatedAsyncioTestCase):
    async def test_supported_literal_uri_overloads_and_authority_boundary(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Overloads.java").write_text("""
                import org.springframework.web.client.RestTemplate;
                import org.springframework.http.HttpMethod;
                class Overloads { void send() {
                    RestTemplate rest = new RestTemplate();
                    rest.getForObject("http://payments/items/{id}", String.class, true);
                    rest.getForEntity("http://payments/items/{id}", String.class, 'A');
                    rest.postForObject("http://payments/items/{id}", null, String.class, 12);
                    rest.postForEntity("http://payments/items/{id}", null, String.class, "blue");
                    rest.put("http://payments/items/{id}", null, -0);
                    rest.delete("http://payments/items/{id}", "blue");
                    rest.headForHeaders("http://payments/items/{id}", "blue");
                    rest.optionsForAllow("http://payments/items/{id}", "blue");
                    rest.exchange("http://payments/items/{id}", HttpMethod.POST, null, String.class, "blue");
                    rest.getForObject("http://{host}/items/{id}", String.class, "payments", "blue");
                } }
            """)
            services = discover_services(target)
            java = await extract_java(target, services)
            rest = with_java_facts(extract_rest(target, services, java), java)
            calls = [o for o in rest.operations if o.file.endswith("/Overloads.java")]
            self.assertEqual(
                [o.path for o in calls],
                [
                    "/items/true",
                    "/items/A",
                    "/items/12",
                    "/items/blue",
                    "/items/0",
                    "/items/blue",
                    "/items/blue",
                    "/items/blue",
                    "/items/blue",
                    None,
                ],
            )
            self.assertTrue(
                all(o.destination == "payments" and not o.path_uncertain for o in calls[:-1])
            )
            self.assertIsNone(calls[-1].destination)
            self.assertTrue(calls[-1].path_uncertain)

    async def test_uri_substitution_requires_literal_values_and_default_handler(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            cases = {
                "Literal": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}?tag={tag}", String.class, 12, "blue");',
                ),
                "Exchange": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.exchange("http://payments/items/{id}", HttpMethod.GET, null, String.class, "blue");',
                ),
                "Symbolic": (
                    "RestTemplate rest = new RestTemplate();",
                    'String url = "http://payments/items/" + id; rest.getForEntity(url, String.class);',
                ),
                "Dot": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, "..");',
                ),
                "Array": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, new Object[]{"blue"});',
                ),
                "Malformed": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id", String.class, "blue");',
                ),
                "Whitespace": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, "a b");',
                ),
                "EncodedTemplate": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items%20x/{id}", String.class, "blue");',
                ),
                "Dynamic": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, id);',
                ),
                "Reserved": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, "a/b");',
                ),
                "Percent": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, "a%20b");',
                ),
                "Map": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, java.util.Map.of("id", "blue"));',
                ),
                "Mismatch": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}/{other}", String.class, "blue");',
                ),
                "Null": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.getForObject("http://payments/items/{id}", String.class, null);',
                ),
                "Custom": (
                    "RestTemplate rest = new RestTemplate(); rest.setUriTemplateHandler(handler);",
                    'rest.getForObject("http://payments/items/{id}", String.class, "blue");',
                ),
                "ArgumentMutation": (
                    "RestTemplate rest = new RestTemplate();",
                    'rest.postForObject("http://payments/items/{id}", configure(rest), String.class, "blue");',
                ),
                "LoopMutation": (
                    "RestTemplate rest = new RestTemplate();",
                    'while (rest.getForObject("http://payments/items/{id}", Boolean.class, "blue")) '
                    "{ rest.setUriTemplateHandler(handler); }",
                ),
                "Injected": (
                    "RestTemplate rest = injected;",
                    'rest.getForObject("http://payments/items/{id}", String.class, "blue");',
                ),
            }
            for name, (setup, call) in cases.items():
                (directory / f"{name}.java").write_text(
                    "import org.springframework.web.client.RestTemplate; import org.springframework.http.HttpMethod; "
                    f"class {name} {{ void send(String id, RestTemplate injected, org.springframework.web.util.UriTemplateHandler handler) {{ {setup} {call} }} }}"
                )
            services = discover_services(target)
            java = await extract_java(target, services)
            rest = with_java_facts(extract_rest(target, services, java), java)
            operations = {
                o.file.rsplit("/", 1)[-1][:-5]: o
                for o in rest.operations
                if o.file.rsplit("/", 1)[-1][:-5] in cases
            }
            self.assertEqual(operations["Literal"].path, "/items/12")
            self.assertEqual(operations["Literal"].query_parameters, ("tag",))
            self.assertTrue(operations["Literal"].query_known)
            self.assertEqual(operations["Exchange"].path, "/items/blue")
            self.assertEqual(operations["Exchange"].method, "GET")
            for name in cases:
                operation = operations[name]
                self.assertEqual(operation.destination, "payments", name)
                gaps = [
                    g
                    for g in rest.coverage
                    if g.file.endswith(f"/{name}.java") and "URI template" in g.detail
                ]
                if name in {"Literal", "Exchange", "Symbolic"}:
                    self.assertFalse(gaps, name)
                else:
                    self.assertTrue(gaps, name)
                    self.assertIsNone(operation.path, name)
                self.assertEqual(
                    operation.path_uncertain, name not in {"Literal", "Exchange"}, name
                )
            self.assertTrue(
                any(
                    g.file.endswith("/Symbolic.java") and "symbolic path suffix" in g.detail
                    for g in rest.coverage
                )
            )

    async def test_review_condition_writes_and_helper_prefix_preserve_uncertainty(self):
        from orchestrator.core.application import ApplicationModel, ContractDocument
        from orchestrator.core.contracts.protobuf import ProtoBundle
        from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
            HardcodedEndpointsValidator,
        )

        with microservices() as target, patch.dict(os.environ, tool_environment()):
            cases = {
                "ConditionMutation": 'String url="http://payments:8080/items"; if ((url=unknown) != null) {} rest.getForObject(url,String.class);',
                "BranchUse": 'String url="http://payments:8080/items"; if ((url=unknown) != null) { rest.getForObject(url,String.class); }',
            }
            for name, body in cases.items():
                (target / f"orders/src/main/java/{name}.java").write_text(
                    "import org.springframework.web.client.RestTemplate; class "
                    + name
                    + " { RestTemplate rest; void f(String unknown) {"
                    + body
                    + "} }"
                )
            helper = 'import org.springframework.web.client.RestTemplate; class Helper { RestTemplate rest; private static String endpoint() { return "http://payments:8080/items/" + System.getenv("ID"); } void f() { rest.getForObject(endpoint(),String.class); } }'
            (target / "orders/src/main/java/Helper.java").write_text(helper)
            services = discover_services(target)
            java = await extract_java(target, services)
            for name in cases:
                call = next(c for c in java.http_calls if c.file.endswith(name + ".java"))
                self.assertFalse(call.destinations)
            rest = with_java_facts(extract_rest(target, services, java), java)
            call = next(o for o in rest.operations if o.file.endswith("Helper.java"))
            self.assertTrue(call.path_uncertain)
            schema = {
                "openapi": "3.0.3",
                "info": {"title": "Payments", "version": "1"},
                "paths": {"/items/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}},
            }
            model = ApplicationModel(
                services,
                (),
                (ContractDocument.from_schema("payments", schema),),
                (),
                rest,
                ProtoBundle((), (), False),
                java=java,
            )
            result = await RestCompatibilityValidator().validate(model)
            self.assertFalse(
                any(
                    v.file.endswith("Helper.java") and v.severity.value == "ERROR"
                    for v in result.violations
                )
            )
            endpoints = await HardcodedEndpointsValidator().validate(model)
            for name in cases:
                self.assertTrue(any(g.file.endswith(name + ".java") for g in endpoints.coverage))

    async def test_loop_uses_qualified_http_site_without_response_contract(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Loop.java").write_text(
                "import org.springframework.web.client.RestTemplate;\nclass Loop {\n RestTemplate rest;\n void send(String url) {\n  for (int i = 0; i < 2; i++) rest.exchange(url, null, null, new Object());\n }\n}\n"
            )
            model = await prepare(target)
            result = await ChattyCallsValidator().validate(model)
            self.assertTrue(any(v.file.endswith("Loop.java") for v in result.violations))
            self.assertTrue(any(c.file.endswith("Loop.java") for c in result.coverage))

    async def test_conditional_generic_exchange_retains_method_path_candidate(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Rebook.java").write_text(
                'import org.springframework.web.client.RestTemplate;\nimport org.springframework.http.HttpMethod;\nclass Rebook {\n RestTemplate rest;\n void send(boolean branch, String id) {\n  String url;\n  if (branch) url = "http://payments/items/" + id;\n  else url = "http://payments/items/" + id;\n  rest.exchange(url, HttpMethod.POST, null, new Object());\n }\n}\n'
            )
            (target / "payments/openapi.yaml").write_text(
                'openapi: 3.0.3\ninfo: {title: Payments, version: "1"}\npaths:\n  /items/{id}:\n    delete:\n      responses: {"200": {description: OK}}\n'
            )
            model = await prepare(target)
            call = next(o for o in model.rest.operations if o.file.endswith("Rebook.java"))
            self.assertEqual(call.method, "POST")
            self.assertEqual(call.destination, "payments")
            self.assertTrue(call.path_uncertain)
            result = await RestCompatibilityValidator().validate(model)
            self.assertTrue(
                any("candidate" in v.issue.lower() and "POST" in v.issue for v in result.violations)
            )

            matching = replace(
                model, rest=replace(model.rest, operations=(replace(call, method="DELETE"),))
            )
            self.assertFalse((await RestCompatibilityValidator().validate(matching)).violations)
            unresolved = replace(
                model,
                rest=replace(
                    model.rest, operations=(replace(call, path="/unknown/{maze_dynamic}"),)
                ),
            )
            uncertain = await RestCompatibilityValidator().validate(unresolved)
            self.assertFalse(uncertain.violations)
            self.assertTrue(uncertain.coverage)

    async def test_finite_destinations_and_mutable_initializer_provenance(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Finite.java").write_text(
                'import org.springframework.web.client.RestTemplate;\nclass Finite {\n RestTemplate rest;\n String mutable = "http://payments:8080/items";\n void send(boolean condition, String unknown) {\n  String url;\n  if (condition) url = "http://payments:8080/items";\n  else url = "http://orders:8081/items";\n  rest.getForObject(url, String.class);\n  rest.getForObject(mutable, String.class);\n  if (condition) url = unknown;\n  rest.getForObject(url, String.class);\n }\n}\n'
            )
            branches = "\n".join(
                f'if (choice == {i}) url = "http://host{i}:8080/items";' for i in range(9)
            )
            (target / "orders/src/main/java/Overflow.java").write_text(
                'class Overflow { org.springframework.web.client.RestTemplate rest; void call(int choice) { String url = "http://base:8080/items";'
                + branches
                + " rest.getForObject(url, String.class); } }"
            )
            (target / "orders/src/main/java/LoopMutation.java").write_text(
                'class LoopMutation { org.springframework.web.client.RestTemplate rest; void send(boolean flag, String unknown) { String url="http://payments:8080/items"; while(flag) { rest.getForObject(url, String.class); url = unknown; } } }'
            )
            facts = await extract_java(target, discover_services(target))
            mutated = next(c for c in facts.http_calls if c.file.endswith("LoopMutation.java"))
            self.assertFalse(mutated.destinations)
            overflow = next(c for c in facts.http_calls if c.file.endswith("Overflow.java"))
            self.assertFalse(overflow.destinations)
            calls = [c for c in facts.http_calls if c.file.endswith("Finite.java")]
            self.assertEqual(
                {d.value for d in calls[0].destinations},
                {"http://payments:8080/items", "http://orders:8081/items"},
            )
            self.assertTrue(all(d.kind == "proven" for d in calls[0].destinations))
            self.assertEqual(calls[1].destinations[0].kind, "initializer_candidate")
            self.assertIsNone(calls[1].destination)
            self.assertFalse(calls[2].destinations)

    async def test_destination_verification_rejects_source_changes_after_witness_read(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Caller.java").write_text(
                '\n                class Caller {\n                    org.springframework.web.client.RestTemplate rest;\n                    void send() {\n                        rest.getForObject("http://payments/items", Integer.class);\n                    }\n                }\n            '
            )
            unrelated = target / "review-notes.txt"
            unrelated.write_text("Before verification\n")
            services = discover_services(target)
            cache = ExtractionCache(target)
            java = await extract_java(target, services, cache=cache)
            rest = with_java_facts(extract_rest(target, services, java, cache=cache), java)
            self.assertTrue(rest.destination_witnesses)
            verify_destinations(target, services, rest, cache=cache)

            def change_source_after_read(*args, **kwargs):
                facts = source_witness_facts(*args, **kwargs)
                unrelated.write_text("Changed after source facts were verified\n")
                return facts

            with (
                patch(
                    "orchestrator.core.java.extraction.source_witness_facts",
                    side_effect=change_source_after_read,
                ),
                self.assertRaises(ValueError),
            ):
                verify_destinations(target, services, rest, cache=cache)

    async def test_explicit_local_resttemplate_retains_request_and_response_types(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Local.java"
            path.write_text(
                'import org.springframework.web.client.RestTemplate;\nclass Local {\n void send() {\n  RestTemplate client = new RestTemplate();\n  client.postForObject("http://payments/items", new Payload(), Payload.class);\n }\n}\nclass Payload { public String value; }\n'
            )
            facts = await extract_java(target, discover_services(target))
            call = next(c for c in facts.http_calls if c.file.endswith("Local.java"))
            self.assertEqual(call.receiver.value, "supported")
            self.assertTrue(
                any(r.file.endswith("Local.java") and r.type == "Payload" for r in facts.requests)
            )
            self.assertTrue(
                any(r.file.endswith("Local.java") and r.type == "Payload" for r in facts.responses)
            )

    async def test_single_return_service_helper_recovers_exchange_destination_without_contract(
        self,
    ):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Caller.java"
            path.write_text(
                'import org.springframework.web.client.RestTemplate;\nclass Caller {\n private RestTemplate rest;\n private String serviceUrl(String name) { return "http://" + name; }\n void call(String id) {\n   String base = serviceUrl("payments");\n   rest.exchange(base + "/items/" + id, null, null, String.class);\n }\n void reassigned(String id) {\n   String base = serviceUrl("payments");\n   base = id;\n   rest.exchange(base + "/items", null, null, String.class);\n }\n private String branching(String name) { if (name.isEmpty()) return "http://orders"; return "http://payments"; }\n void unknown(String id) {\n   rest.exchange(branching(id) + "/items", null, null, String.class);\n }\n}\n'
            )
            prepared = await prepare(target)
            calls = [c for c in prepared.calls if c.file.name == "Caller.java"]
            self.assertEqual([c.destination for c in calls], ["payments", None, None])
            self.assertEqual(
                sum(w.file.endswith("Caller.java") for w in prepared.rest.destination_witnesses), 1
            )
            self.assertTrue(
                any("exchange response-contract" in c.detail for c in prepared.rest.coverage)
            )
            expected = call_graph(prepared)
            shutil.rmtree(target)
            self.assertFalse(target.exists())
            graph = call_graph(prepared)
            self.assertEqual(graph.graph["calls"], expected.graph["calls"])
            self.assertEqual(set(graph.edges), set(expected.edges))

    async def test_http_argument_comments_preserve_routes_and_response_checks(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/CommentedArguments.java"
            path.write_text(
                '\n                class CommentedArguments {\n                    org.springframework.web.client.RestTemplate rest;\n                    void plain() {\n                        rest.getForObject("http://payments/removed", Integer.class);\n                        rest.getForObject("http://payments/items", Integer.class);\n                    }\n                    void commented() {\n                        rest.getForObject(/* endpoint */ "http://payments/removed", Integer.class);\n                        rest.getForObject("http://payments/items", /* response */ Integer.class);\n                    }\n                    void both() {\n                        rest.getForObject( // endpoint on the next line\n                            "http://payments/removed", /* response */ Integer.class);\n                        rest.getForObject(/* endpoint */ "http://payments/items", Integer /* type */ .class);\n                    }\n                }\n            '
            )
            (target / "payments/openapi.yaml").write_text(
                "\nopenapi: 3.0.3\ninfo: {title: Payments, version: 1.0.0}\npaths:\n  /items:\n    get:\n      responses:\n        '200':\n          description: OK\n          content:\n            application/json:\n              schema: {type: string}\n"
            )
            java = await extract_java(target, discover_services(target))
            calls = tuple(call for call in java.http_calls if call.file.endswith(path.name))
            self.assertEqual(len(calls), 6)
            self.assertEqual(
                [call.arguments for call in calls[:2]] * 3, [call.arguments for call in calls]
            )
            _ingestion_cache = ExtractionCache(target, java=java)
            facts = await rest_facts(target, cache=_ingestion_cache)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            graph = call_graph(await captured_model(target))
            operations = [op for op in facts.operations if op.file.endswith(path.name)]
            self.assertEqual(
                [(op.destination, op.path, op.response_type) for op in operations],
                [
                    ("payments", "/removed", "java.lang.Integer"),
                    ("payments", "/items", "java.lang.Integer"),
                ]
                * 3,
            )
            findings = [v for v in result.errors if v.file.endswith(path.name)]
            self.assertEqual(len(findings), 6)
            self.assertEqual([v.issue for v in findings[:2]] * 3, [v.issue for v in findings])
            self.assertIn("/removed", findings[0].issue)
            self.assertIn("incompatible", findings[1].issue)
            self.assertFalse(any(g.file.endswith(path.name) for g in result.coverage))
            self.assertEqual(
                [call.destination for call in graph.graph["calls"] if call.file.name == path.name],
                ["payments"] * 6,
            )

    async def test_helpers_shadowing_and_unresolved_receivers_do_not_invent_bindings(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Receivers.java"
            path.write_text(
                '\n                class Helper {\n                    Integer getForObject(String key, Class<Integer> type) { return 1; }\n                }\n                class Receivers {\n                    org.springframework.web.client.RestTemplate rest;\n                    Helper helper;\n                    void mixed() { helper.getForObject("http://payments/removed", Integer.class); rest.getForObject("http://payments/items", Integer.class); }\n                    void parameter(Helper rest) { rest.getForObject("http://payments/removed", Integer.class); }\n                    void local() { Helper rest = new Helper(); rest.getForObject("http://payments/removed", Integer.class); }\n                    void field(Helper rest) { this.rest.getForObject("http://payments/items", Integer.class); }\n                    void inferred() { var client = factory(); client.getForObject("http://payments/removed", Integer.class); }\n                    void unknown() { factory().getForObject("http://payments/removed", Integer.class); }\n                }\n            '
            )
            (target / "payments/openapi.yaml").write_text(
                "\nopenapi: 3.0.3\ninfo: {title: Payments, version: 1.0.0}\npaths:\n  /items:\n    get:\n      responses:\n        '200':\n          description: OK\n          content:\n            application/json:\n              schema: {type: integer}\n"
            )
            facts = await rest_facts(target)
            operations = [op for op in facts.operations if op.file.endswith("Receivers.java")]
            self.assertEqual(
                [(op.destination, op.path) for op in operations],
                [("payments", "/items"), ("payments", "/items"), (None, None), (None, None)],
            )
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(result.errors)
            self.assertTrue(
                any(
                    c.reason is CoverageReason.UNSUPPORTED and "receiver" in c.detail
                    for c in result.coverage
                )
            )
            graph = call_graph(await captured_model(target))
            calls = [call for call in graph.graph["calls"] if call.file.name == path.name]
            self.assertEqual(
                [call.destination for call in calls], ["payments", "payments", None, None]
            )

    async def test_known_helpers_leave_no_candidate_coverage(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for source in target.rglob("*.java"):
                source.unlink()
            path = target / "orders/src/main/java/LocalOnly.java"
            path.write_text(
                '\n                class Helper {\n                    Integer exchange(String url) { return 1; }\n                    Integer getForObject(String url, Class<Integer> type) { return 1; }\n                }\n                class LocalOnly {\n                    Helper helper; Class<Integer> dynamic;\n                    void call() { helper.exchange("http://payments/items"); helper.getForObject("http://payments/{id}", dynamic); }\n                }\n            '
            )
            raw = extract_rest(
                target,
                discover_services(target),
                await extract_java(target, discover_services(target)),
            )
            self.assertEqual(len(raw.coverage), 3)
            self.assertTrue(all(issue.column > 0 and issue.call_name for issue in raw.coverage))
            facts = await rest_facts(target)
            self.assertFalse(facts.operations)
            self.assertFalse(facts.clients)
            self.assertFalse(facts.coverage)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(result.coverage)
            self.assertFalse(result.violations)
            _ingestion_cache = ExtractionCache(target)
            graph = call_graph(await captured_model(target))
            self.assertFalse(
                [issue for issue in graph.graph["coverage"] if issue.call_name is not None]
            )
            self.assertFalse(graph.graph["calls"])

    async def test_same_line_helpers_do_not_remove_real_or_unknown_call_coverage(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Mixed.java"
            path.write_text(
                '\n                class Helper { Integer exchange(String url) { return 1; } Integer getForObject(String url, Class<Integer> type) { return 1; } }\n                class Mixed {\n                    Helper helper; org.springframework.web.client.RestTemplate rest; UnknownClient unknown; Class<Integer> dynamic;\n                    void call() { helper.exchange("http://payments/items"); rest.exchange("http://payments/items", GET, null, Integer.class); unknown.exchange("http://payments/items"); helper.getForObject("http://payments/{id}", dynamic); rest.getForObject("http://payments/{id}", dynamic); }\n                }\n            '
            )
            java = await extract_java(target, discover_services(target))
            raw = extract_rest(target, discover_services(target), java)
            normalized = with_java_facts(raw, java)
            issues = [issue for issue in normalized.coverage if issue.file.endswith(path.name)]
            self.assertEqual(len(issues), 4)
            self.assertEqual(sum(issue.call_name == "exchange" for issue in issues), 2)
            self.assertEqual(sum(issue.call_name == "getForObject" for issue in issues), 2)
            self.assertEqual(with_java_facts(normalized, java).coverage, normalized.coverage)
            prepared = await prepare(target)
            expected = await RestCompatibilityValidator().validate(prepared)
            shutil.rmtree(target)
            self.assertFalse(target.exists())
            result = await RestCompatibilityValidator().validate(prepared)
            self.assertEqual(result.to_dict(), expected.to_dict())
            self.assertTrue(all(issue in prepared.rest.coverage for issue in issues))

    async def test_receiver_ancestry_uses_the_declarations_own_source(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            (directory / "CustomRestTemplate.java").write_text(
                "\n                import org.springframework.web.client.RestTemplate;\n                class CustomRestTemplate extends RestTemplate {}\n            "
            )
            (directory / "UnresolvedTemplate.java").write_text(
                "class UnresolvedTemplate extends MissingDependency {}"
            )
            (directory / "SeparateCaller.java").write_text(
                '\n                class SeparateCaller {\n                    CustomRestTemplate supported; UnresolvedTemplate unresolved;\n                    void call() { supported.getForObject("http://payments/items", Integer.class); unresolved.getForObject("http://payments/items", Integer.class); }\n                }\n            '
            )
            facts = await rest_facts(target)
            calls = [op for op in facts.operations if op.file.endswith("SeparateCaller.java")]
            self.assertEqual(
                [(op.destination, op.path) for op in calls], [("payments", "/items"), (None, None)]
            )
            self.assertTrue(
                any(
                    "receiver" in issue.detail
                    for issue in facts.coverage
                    if issue.file.endswith("SeparateCaller.java")
                )
            )
            graph = call_graph(await captured_model(target))
            calls = [
                call for call in graph.graph["calls"] if call.file.name == "SeparateCaller.java"
            ]
            self.assertEqual([call.destination for call in calls], ["payments", None])

    async def test_unresolved_simple_names_require_affirmative_spring_provenance(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            for name, imports in {
                "Wildcard": "import com.example.helpers.*;",
                "ExplicitHelper": "import com.example.helpers.RestTemplate;",
                "NoImport": "",
                "Spring": "import org.springframework.web.client.RestTemplate;",
                "SpringWildcard": "import org.springframework.web.client.*;",
                "ConflictingWildcards": "import org.springframework.web.client.*; import com.example.helpers.*;",
            }.items():
                (directory / f"{name}.java").write_text(
                    imports
                    + f'class {name} {{ RestTemplate client; void call() {{ client.getForObject("http://payments/items", Integer.class); }} }}'
                )
            facts = await rest_facts(target)
            for name in ("Wildcard", "ExplicitHelper", "NoImport", "ConflictingWildcards"):
                call = next(
                    op for op in facts.operations if op.file.rsplit("/", 1)[-1] == f"{name}.java"
                )
                self.assertIsNone(call.destination)
                self.assertIsNone(call.path)
                self.assertTrue(
                    any(
                        "receiver" in issue.detail and issue.file == call.file
                        for issue in facts.coverage
                    )
                )
            for name in ("Spring", "SpringWildcard"):
                call = next(
                    op for op in facts.operations if op.file.rsplit("/", 1)[-1] == f"{name}.java"
                )
                self.assertEqual((call.destination, call.path), ("payments", "/items"))
            graph = call_graph(await captured_model(target))
            for name in ("Wildcard", "ExplicitHelper", "NoImport", "ConflictingWildcards"):
                self.assertTrue(
                    all(
                        call.destination is None
                        for call in graph.graph["calls"]
                        if call.file.name == f"{name}.java"
                    )
                )

    async def test_direct_api_rebuilds_after_source_edits_in_same_event_loop(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            first = call_graph(await captured_model(target))
            self.assertNotIn(("inventory", "orders"), first.edges)
            (target / "inventory/src/main/java/NewClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="orders") interface NewClient {}'
            )
            second = call_graph(await captured_model(target))
            self.assertIsNot(first, second)
            self.assertIn(("inventory", "orders"), second.edges)

    async def test_same_line_helper_loop_does_not_capture_http_call_outside_loop(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for source in target.rglob("*.java"):
                source.unlink()
            path = target / "orders/src/main/java/LoopReceivers.java"
            path.write_text(
                '\n                class Helper { Integer getForObject(String url, Class<Integer> type) { return 1; } }\n                class LoopReceivers {\n                    Helper helper; org.springframework.web.client.RestTemplate rest;\n                    void outside() { for (int i = 0; i < 2; i++) { helper.getForObject("http://payments/items", Integer.class); } rest.getForObject("http://payments/items", Integer.class); }\n                    void inside() { for (int i = 0; i < 2; i++) { helper.getForObject("http://payments/items", Integer.class); rest.getForObject("http://payments/items", Integer.class); } }\n                }\n            '
            )
            result = await ChattyCallsValidator().validate(await captured_model(target))
            self.assertEqual(len(result.violations), 1)
            self.assertEqual(result.violations[0].line_number, 6)
            self.assertFalse(result.coverage)
            prepared = await prepare(target)
            self.assertTrue(prepared.rest.loops)
            self.assertTrue(all(loop.column > 0 for loop in prepared.rest.loops))
            shutil.rmtree(target)
            self.assertFalse(target.exists())
            restored_result = await ChattyCallsValidator().validate(prepared)
            self.assertEqual(restored_result, result)

    async def test_supplementary_characters_preserve_java_call_identity(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for source in target.rglob("*.java"):
                source.unlink()
            path = target / "orders/src/main/java/UnicodeCalls.java"
            path.write_text(
                '\n                class Helper { Integer exchange(String url) { return 1; } }\n                class UnicodeCalls {\n                    org.springframework.web.client.RestTemplate rest; Helper helper; Class<Integer> dynamic;\n                    void call() {\n                        for (int i = 0; i < 2; i++) { String label = "😀"; /* 😀 */ rest.getForObject("http://payments/removed", Integer.class); }\n                        /* 😀 */ rest.exchange("http://payments/items", GET, null, Integer.class); helper.exchange("http://payments/items");\n                        /* 😀 */ rest.getForObject("http://payments/{id}", dynamic);\n                    }\n                }\n            '
            )
            (target / "payments/openapi.yaml").write_text(
                "\nopenapi: 3.0.3\ninfo: {title: Payments, version: 1.0.0}\npaths:\n  /items:\n    get:\n      responses:\n        '200':\n          description: OK\n          content:\n            application/json:\n              schema: {type: integer}\n"
            )
            java = await extract_java(target, discover_services(target))
            raw = extract_rest(target, discover_services(target), java)
            identities = {(c.file, c.line, c.column, c.name) for c in java.http_calls}
            for operation in raw.operations:
                self.assertIn(
                    (operation.file, operation.line, operation.column, operation.call_name),
                    identities,
                )
            for binding in raw.clients:
                self.assertIn((binding.file, binding.line, binding.column, "exchange"), identities)
            for issue in raw.coverage:
                self.assertIn((issue.file, issue.line, issue.column, issue.call_name), identities)
            normalized = with_java_facts(raw, java)
            self.assertEqual([op.destination for op in normalized.operations], ["payments"] * 2)
            self.assertEqual(len(normalized.clients), 1)
            self.assertFalse(any("receiver" in issue.detail for issue in normalized.coverage))
            self.assertEqual(len(normalized.coverage), 3)
            _ingestion_cache = ExtractionCache(target, rest=normalized)
            rest_result = await RestCompatibilityValidator().validate(await captured_model(target))
            chatty_result = await ChattyCallsValidator().validate(await captured_model(target))
            graph = call_graph(await captured_model(target))
            self.assertEqual(len(rest_result.errors), 1)
            self.assertIn("/removed", rest_result.errors[0].issue)
            self.assertEqual(len(chatty_result.violations), 1)
            self.assertEqual(chatty_result.violations[0].line_number, 6)
            self.assertFalse(chatty_result.coverage)
            self.assertEqual(
                [c.destination for c in graph.graph["calls"] if c.file.name == path.name],
                ["payments"] * 3,
            )

    async def test_ast_calls_keep_same_line_payload_types_separate(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/PayloadCalls.java"
            path.write_text(
                '\n                class InputA { Integer count; }\n                class InputB { String label; }\n                class PayloadCalls {\n                    org.springframework.web.client.RestTemplate rest;\n                    void call() { rest.getForObject("http://payments/count", Integer.class); rest.getForObject("http://payments/label", String.class); rest.postForObject("http://payments/count", new InputA(), Integer.class); rest.postForObject("http://payments/label", new InputB(), String.class); }\n                    void multiline() { rest\n                        .getForObject("http://payments/count", Integer.class); }\n                }\n            '
            )
            facts = await rest_facts(target)
            calls = [op for op in facts.operations if op.file.endswith(path.name)]
            self.assertEqual(
                [op.response_type for op in calls],
                [
                    "java.lang.Integer",
                    "java.lang.String",
                    "java.lang.Integer",
                    "java.lang.String",
                    "java.lang.Integer",
                ],
            )
            self.assertEqual([op.request_type for op in calls[2:4]], ["InputA", "InputB"])
            self.assertTrue(all(op.destination == "payments" for op in calls))
            self.assertFalse(any("ambiguous" in (op.response_type or "") for op in calls))

    async def test_module_only_service_retains_coverage_and_affected_selection(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for file in target.rglob("*.java"):
                file.unlink()
            directory = target / "module_consumer"
            directory.mkdir()
            (directory / "package.json").write_text(
                '{"name":"module_consumer","version":"1.0.0","type":"module"}'
            )
            source = directory / "client.mjs"
            source.write_text('fetch("http://payments/items");\n')
            prepared = await prepare(target)
            capabilities = tuple(
                c for c in prepared.rest.capabilities if c.service == "module_consumer"
            )
            self.assertTrue(capabilities)
            self.assertTrue(all(c.status is CapabilityStatus.UNSUPPORTED for c in capabilities))
            gaps = tuple(
                g for g in prepared.rest.coverage if g.file == "module_consumer/client.mjs"
            )
            self.assertEqual(len(gaps), 1)
            self.assertIs(gaps[0].reason, CoverageReason.UNSUPPORTED_SOURCE)
            self.assertIn("JavaScript", gaps[0].detail)
            self.assertFalse(prepared.calls)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(all(g in result.coverage for g in gaps))
            self.assertTrue(result.coverage)
            for extension, language in (
                (".cjs", "JavaScript"),
                (".mts", "TypeScript"),
                (".cts", "TypeScript"),
            ):
                with self.subTest(extension=extension):
                    source = source.rename(directory / ("client" + extension))
                    inventory, coverage = extraction_capabilities(target, prepared.services)
                    self.assertTrue(
                        all(
                            c.status is CapabilityStatus.UNSUPPORTED
                            for c in inventory
                            if c.service == "module_consumer"
                        )
                    )
                    gap = next(g for g in coverage if g.file == "module_consumer/" + source.name)
                    self.assertIs(gap.reason, CoverageReason.UNSUPPORTED_SOURCE)
                    self.assertIn(language, gap.detail)

    async def test_capabilities_expose_unsupported_sources_and_unmatched_clients(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "python_api"
            directory.mkdir()
            (directory / "pyproject.toml").write_text(
                '[project]\nname="python_api"\nversion="0.1.0"\n'
            )
            (directory / "main.py").write_text('import httpx\nhttpx.get("http://payments/items")\n')
            (target / "orders/src/main/java/Unsupported.java").write_text(
                '\n                import java.net.http.HttpClient;\n                @org.springframework.cloud.openfeign.FeignClient(name="payments") interface Unmatched { Integer fetch(); }\n            '
            )
            prepared = await prepare(target)
            gaps = prepared.rest.coverage
            self.assertTrue(
                any(
                    g.reason is CoverageReason.UNSUPPORTED_SOURCE and g.file == "python_api/main.py"
                    for g in gaps
                )
            )
            self.assertTrue(
                any(
                    g.reason is CoverageReason.UNSUPPORTED_SOURCE
                    and g.file.endswith("Unsupported.java")
                    for g in gaps
                )
            )
            self.assertTrue(
                any("AST-recognized" in g.detail and g.call_name == "fetch" for g in gaps)
            )
            capabilities = prepared.rest.capabilities
            self.assertTrue(
                any(
                    c.service == "python_api" and c.status is CapabilityStatus.UNSUPPORTED
                    for c in capabilities
                )
            )
            shutil.rmtree(target)
            self.assertFalse(target.exists())
            rest_result = await RestCompatibilityValidator().validate(prepared)
            chatty_result = await ChattyCallsValidator().validate(prepared)
            graph_result = call_graph(prepared)
            version_result = await ApiVersioningValidator().validate(prepared)
            self.assertTrue(version_result.capabilities)
            self.assertTrue(
                any(g.reason is CoverageReason.UNSUPPORTED_SOURCE for g in version_result.coverage)
            )
            self.assertEqual(graph_result.graph["capabilities"], capabilities)
            self.assertTrue(rest_result.capabilities)
            self.assertTrue(chatty_result.capabilities)
            self.assertTrue(chatty_result.coverage)
            self.assertEqual(
                rest_result.to_dict()["capabilities"],
                [c.to_dict() for c in rest_result.capabilities],
            )

    async def test_ast_client_ownership_handles_multiple_declarations_on_one_line(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/MultipleClients.java"
            path.write_text(
                'class Unrelated {} @org.springframework.cloud.openfeign.FeignClient(name="payments") interface First { @GetMapping("/count") Integer count(); @GetMapping("/label") String label(); } @org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") interface Second { @GET @Path("/count") Integer count(); }'
            )
            facts = await rest_facts(target)
            operations = [op for op in facts.operations if op.file.endswith(path.name)]
            self.assertEqual([op.path for op in operations], ["/count", "/label", "/count"])
            self.assertEqual(
                [op.response_type for op in operations],
                ["java.lang.Integer", "java.lang.String", "java.lang.Integer"],
            )
            self.assertEqual(len({op.column for op in operations}), 3)
            self.assertFalse(any(g.file.endswith(path.name) for g in facts.coverage))

    async def test_captured_java_cache_hits_reuse_identities_and_read_original_once(self):
        from collections import Counter
        from pathlib import Path

        original_extract = extract_java
        original_open = Path.open
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            reads, caches = [], []

            def open_source(path, mode="r", *args, **kwargs):
                if mode == "rb" and path.is_relative_to(target):
                    reads.append(path)
                return original_open(path, mode, *args, **kwargs)

            async def cached_java(root, services, *, cache):
                facts = await original_extract(root, services, cache=cache)
                self.assertIsNotNone(cache.captured_hashes)
                files = frozenset(s.path for i in cache.java_inputs for s in i.sources)
                with (
                    patch(
                        "orchestrator.core.java.extraction.source_inputs",
                        side_effect=AssertionError("No source inventory on a cache hit"),
                    ),
                    patch(
                        "orchestrator.core.java.inputs.input_identity",
                        side_effect=AssertionError("No repeated source hashing"),
                    ),
                ):
                    self.assertIs(await original_extract(root, services, cache=cache), facts)
                    cache.verify_java_context()
                    self.assertIs(source_witness_facts(root, services, files, cache), facts)
                (root / "analyzer.log").write_text("Ignored analysis log")
                caches.append(cache)
                return facts

            with (
                patch.object(Path, "open", open_source),
                patch("orchestrator.pipeline.ingestion.extract_java", side_effect=cached_java),
            ):
                model = await captured_model(target)
            self.assertEqual(len(caches), 1)
            self.assertTrue(reads)
            self.assertEqual(set(Counter(reads).values()), {1})
            self.assertTrue(model.java_inputs)

    async def test_final_capture_boundary_rejects_tool_mutation_in_candidate_and_baseline(self):
        import tempfile
        from pathlib import Path

        from orchestrator.pipeline import ingestion

        for scope in ("candidate", "baseline"):
            for operation in ("change_java", "change_config", "add_java", "delete_java"):
                with (
                    self.subTest(scope=scope, operation=operation),
                    microservices() as target,
                    tempfile.TemporaryDirectory() as directory,
                    patch.dict(os.environ, tool_environment()),
                ):
                    baseline = Path(directory) / "old"
                    if scope == "baseline":
                        shutil.copytree(target, baseline)
                    original_files = {
                        p: p.read_bytes()
                        for base in (target, baseline)
                        if base.exists()
                        for p in base.rglob("*")
                        if p.is_file()
                    }

                    extract_name = "_extract" if scope == "candidate" else "_extract_baseline"
                    original_extract = getattr(ingestion, extract_name)

                    async def mutate(
                        root,
                        captured,
                        deployment=None,
                        *,
                        scope=scope,
                        operation=operation,
                        extract=original_extract,
                    ):
                        model = (
                            await extract(root, captured, deployment)
                            if scope == "candidate"
                            else await extract(root, captured)
                        )
                        if root.name == scope:
                            if operation == "add_java":
                                (root / "Injected.java").write_text("class Injected {}")
                            elif operation == "change_config":
                                source = next(root.rglob("application.properties"))
                                source.write_text(source.read_text() + "\nchanged.setting=true\n")
                            else:
                                source = next(root.rglob("*.java"))
                                if operation == "delete_java":
                                    source.unlink()
                                else:
                                    source.write_text(source.read_text() + "\n// changed by tool\n")
                        return model

                    with patch.object(ingestion, extract_name, side_effect=mutate):
                        with self.assertRaisesRegex(ValueError, "Captured source changed"):
                            await captured_model(target, baseline if scope == "baseline" else None)
                    self.assertTrue(
                        all(p.read_bytes() == content for p, content in original_files.items())
                    )
