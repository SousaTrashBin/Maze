"""Real oasdiff findings retain API-wide policy with supplementary source context."""

import unittest
from dataclasses import replace

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.oasdiff import compare_openapi
from orchestrator.core.java.models import JavaResponseKind


class EvolutionConsumerTests(unittest.IsolatedAsyncioTestCase):
    def document(self):
        return {
            "openapi": "3.0.3",
            "info": {"title": "Items", "version": "1"},
            "paths": {"/items/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }

    async def test_contract_without_info_is_compared_and_can_be_removed(self):
        spec = {
            "openapi": "3.0.3",
            "paths": {"/orders": {"get": {"responses": {"200": {"description": "ok"}}}}},
        }
        self.assertEqual(await compare_openapi({"orders": spec}, {"orders": spec}), ())
        self.assertTrue(await compare_openapi({"orders": spec}, {}))

    async def test_removed_operation_keeps_generic_finding_and_adds_source_context(self):
        previous = {
            "openapi": "3.0.3",
            "info": {"title": "Items", "version": "1"},
            "paths": {"/items/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }
        current = previous | {"paths": {"/items/{id}": {}}}
        call = RestOperation(
            "consumer",
            "producer",
            "consumer/Client.java",
            4,
            "GET",
            "/items/1",
            response_kind=JavaResponseKind.CALL,
            column=8,
        )
        generic = await compare_openapi({"producer": previous}, {"producer": current})
        findings = await compare_openapi(
            {"producer": previous}, {"producer": current}, consumer_operations=(call,)
        )
        removed = [
            v for v in findings if v.rule_id == "maze:oasdiff-api-removed-without-deprecation"
        ]
        self.assertEqual(len(removed), 1)
        self.assertEqual(len(findings), len(generic))
        self.assertEqual(
            [(v.rule_id, v.issue, v.severity, v.details, v.tool_message) for v in findings],
            [(v.rule_id, v.issue, v.severity, v.details, v.tool_message) for v in generic],
        )
        self.assertIsNotNone(removed[0].presentation)
        assert removed[0].presentation is not None
        assert generic[0].presentation is not None
        self.assertEqual(removed[0].presentation.identity, generic[0].presentation.identity)
        entity = next(
            e for e in removed[0].presentation.entities if e.label == "Known source-bound consumers"
        )
        self.assertEqual(len(entity.items), 1)
        self.assertIn("consumer/Client.java:4:8", entity.items[0])
        self.assertIn("source call site", entity.items[0])
        self.assertIn("reachability unknown", entity.items[0])

    async def test_nonroot_servers_match_only_effective_request_paths(self):
        previous = self.document() | {"servers": [{"url": "/edge"}]}
        current = previous | {"paths": {"/items/{id}": {}}}
        call = RestOperation(
            "consumer",
            "producer",
            "consumer/Client.java",
            4,
            "GET",
            "/items/123",
            response_kind=JavaResponseKind.CALL,
        )
        for path, expected in (("/items/123", 0), ("/edge/items/123", 1)):
            with self.subTest(path=path):
                findings = await compare_openapi(
                    {"producer": previous},
                    {"producer": current},
                    consumer_operations=(replace(call, path=path),),
                )
                self.assertEqual(len(findings), 1)
                assert findings[0].presentation is not None
                entity = next(
                    e
                    for e in findings[0].presentation.entities
                    if e.label == "Known source-bound consumers"
                )
                self.assertEqual(len(entity.items), expected)

    async def test_absolute_authority_without_selected_binding_remains_unknown(self):
        call = RestOperation(
            "consumer",
            "producer",
            "consumer/Client.java",
            4,
            "GET",
            "/edge/items/123",
            response_kind=JavaResponseKind.CALL,
        )
        for url in (
            "https://producer/edge",
            "https://unrelated.example/edge",
            "https://unrelated.example:999999/edge",
        ):
            previous = self.document() | {"servers": [{"url": url}]}
            current = previous | {"paths": {"/items/{id}": {}}}
            with self.subTest(url=url):
                findings = await compare_openapi(
                    {"producer": previous}, {"producer": current}, consumer_operations=(call,)
                )
                self.assertEqual(len(findings), 1)
                assert findings[0].presentation is not None
                entity = next(
                    e
                    for e in findings[0].presentation.entities
                    if e.label == "Known source-bound consumers"
                )
                self.assertFalse(entity.items)

    async def test_unknown_or_alternate_method_consumers_never_erase_findings(self):
        previous = self.document()
        current = previous | {"paths": {"/items/{id}": {}}}
        call = RestOperation("consumer", "producer", "Client.java", 4, "POST", "/items/1")
        for operations in ((), (call,), (replace(call, destination=None, method="GET"),)):
            with self.subTest(operations=operations):
                findings = await compare_openapi(
                    {"producer": previous},
                    {"producer": current},
                    consumer_operations=operations,
                )
                self.assertEqual(
                    [v.rule_id for v in findings], ["maze:oasdiff-api-removed-without-deprecation"]
                )
                assert findings[0].presentation is not None
                entity = next(
                    e
                    for e in findings[0].presentation.entities
                    if e.label == "Known source-bound consumers"
                )
                self.assertEqual(entity.items, ())
                self.assertIn("unknown", entity.value.lower())

    async def test_removed_template_has_no_context_for_a_competing_literal_route(self):
        previous = self.document()
        previous["paths"]["/items/current"] = {"get": {"responses": {"200": {"description": "OK"}}}}
        current = previous | {
            "paths": {"/items/{id}": {}, "/items/current": previous["paths"]["/items/current"]}
        }
        call = RestOperation("consumer", "producer", "Client.java", 4, "GET", "/items/current")
        findings = await compare_openapi(
            {"producer": previous}, {"producer": current}, consumer_operations=(call,)
        )
        self.assertEqual(len(findings), 1)
        assert findings[0].presentation is not None
        entity = next(
            e
            for e in findings[0].presentation.entities
            if e.label == "Known source-bound consumers"
        )
        self.assertEqual(entity.items, ())

    async def test_new_literal_route_in_current_prevents_false_removed_template_context(self):
        previous = self.document()
        current = previous | {
            "paths": {"/items/current": {"get": {"responses": {"200": {"description": "OK"}}}}}
        }
        call = RestOperation("consumer", "producer", "Client.java", 4, "GET", "/items/current")
        findings = await compare_openapi(
            {"producer": previous}, {"producer": current}, consumer_operations=(call,)
        )
        self.assertTrue(findings)
        for finding in findings:
            assert finding.presentation is not None
            entity = next(
                e
                for e in finding.presentation.entities
                if e.label == "Known source-bound consumers"
            )
            self.assertEqual(entity.items, ())
