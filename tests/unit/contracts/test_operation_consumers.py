"""Source context preserves method/owner/route identity and unknown semantics."""

import unittest
from dataclasses import replace

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.operation_consumers import operation_consumers
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.java.models import JavaResponseKind


class OperationConsumerTests(unittest.TestCase):
    def setUp(self):
        self.call = RestOperation(
            "consumer",
            "producer",
            "consumer/Client.java",
            3,
            "GET",
            "/items/123",
            response_kind=JavaResponseKind.CALL,
            column=9,
        )

    def test_whole_segment_templates_preserve_declaration_semantics(self):
        declaration = replace(
            self.call, path="/items/{id}", response_kind=JavaResponseKind.DECLARATION
        )
        for call in (self.call, declaration):
            with self.subTest(call=call):
                matches = operation_consumers("producer", "get", "/items/{key}", (call,))
                self.assertEqual(len(matches), 1)
                self.assertEqual((matches[0].owner, matches[0].method), ("producer", "GET"))
                self.assertIn("reachability unknown", matches[0].describe())
                self.assertIn(
                    "source call site" if call == self.call else "source operation declaration",
                    matches[0].describe(),
                )
        self.assertEqual(operation_consumers("producer", "GET", "/items/123", (declaration,)), ())

    def test_unsupported_paths_and_unresolved_bindings_abstain(self):
        for path in (
            "/items/${ID}",
            "/items/a?b",
            "/items/a#b",
            "/items/a%2Fb",
            "/items/*",
            "/items/{id:.*}",
            "/items/prefix{id}",
            "/items/{id}suffix",
            "/items//123",
            "/items/../123",
            "/items/./123",
            "/items/a\\b",
            "/items/a b",
            "items/123",
            "/items/{id}/{id}",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    operation_consumers("producer", "GET", path, (replace(self.call, path=path),)),
                    (),
                )
                self.assertEqual(
                    operation_consumers(
                        "producer", "GET", "/items/{id}", (replace(self.call, path=path),)
                    ),
                    (),
                )
        for call in (
            replace(self.call, destination=None),
            replace(self.call, destination="other"),
            replace(self.call, method="POST"),
            replace(self.call, path=None),
            replace(self.call, path="/edge/items/123"),
        ):
            with self.subTest(call=call):
                self.assertEqual(operation_consumers("producer", "GET", "/items/{id}", (call,)), ())
        self.assertEqual(operation_consumers("producer", "ANY", "/items/{id}", (self.call,)), ())

    def test_selected_contract_rewrite_overrides_destination_without_unknown_fallback(self):
        call = replace(
            self.call,
            destination=None,
            path="/gateway/items/123",
            contract_owner="external:spec.json",
            contract_path="/items/123",
        )
        matches = operation_consumers("external:spec.json", "GET", "/items/{id}", (call,))
        self.assertEqual(len(matches), 1)
        self.assertEqual((matches[0].owner, matches[0].path), ("external:spec.json", "/items/123"))
        for unknown in (
            replace(call, contract_path=None),
            replace(call, contract_coverage_reason=CoverageReason.AMBIGUOUS_SERVICE),
            replace(self.call, contract_owner="other", contract_path=None),
            replace(self.call, contract_coverage_reason=CoverageReason.UNSUPPORTED),
        ):
            with self.subTest(call=unknown):
                self.assertEqual(
                    operation_consumers("producer", "GET", "/items/{id}", (unknown,)), ()
                )
                self.assertEqual(
                    operation_consumers("external:spec.json", "GET", "/items/{id}", (unknown,)), ()
                )

    def test_source_identity_keeps_distinct_routes_and_deduplicates_only_exact_matches(self):
        alternate = replace(self.call, path="/items/456")
        matches = operation_consumers(
            "producer",
            "GET",
            "/items/{id}",
            (
                alternate,
                self.call,
                self.call,
            ),
        )
        self.assertEqual([m.path for m in matches], ["/items/123", "/items/456"])
        self.assertEqual(len({m.describe() for m in matches}), 2)
        calls = tuple(replace(self.call, path=f"/items/{n}") for n in range(20))
        self.assertEqual(
            [m.path for m in operation_consumers("producer", "GET", "/items/{id}", calls)],
            sorted(c.path for c in calls if c.path is not None),
        )

    def test_competing_contract_routes_never_assign_a_caller_to_a_removed_template(self):
        operation = {"responses": {"200": {"description": "OK"}}}
        document = {
            "paths": {
                "/items/{id}": {"get": operation},
                "/items/current": {"get": operation},
            }
        }
        for call in (
            replace(self.call, path="/items/current"),
            replace(self.call, path="/items/{key}", response_kind=JavaResponseKind.DECLARATION),
        ):
            with self.subTest(call=call):
                self.assertEqual(
                    operation_consumers(
                        "producer",
                        "GET",
                        "/items/{id}",
                        (call,),
                        document=document,
                    ),
                    (),
                )
        self.assertEqual(
            len(
                operation_consumers(
                    "producer",
                    "GET",
                    "/items/{id}",
                    (self.call,),
                    document=document,
                )
            ),
            1,
        )
        document["paths"]["/items/{key}"] = {"get": operation}
        self.assertEqual(
            operation_consumers(
                "producer",
                "GET",
                "/items/{id}",
                (self.call,),
                document=document,
            ),
            (),
        )

    def test_unknown_server_inputs_never_fall_back_to_root_paths(self):
        operation = {"responses": {"200": {"description": "OK"}}}
        for servers in (
            None,
            "bad",
            [{"url": ""}],
            [{"url": "ftp://producer/"}],
            [{"url": "http:///"}],
            [{"url": "http://producer/?x=1"}],
            [{"url": "https://producer/{base}"}],
            [{"url": "/"}, {"url": "/edge"}],
            [{"url": "http://producer/"}, {"url": "http://other/"}],
            [{"url": "/edge//"}],
            [{"url": " http://producer/"}],
        ):
            document = {"paths": {"/items/{id}": {"get": operation}}, "servers": servers}
            with self.subTest(servers=servers):
                self.assertEqual(
                    operation_consumers(
                        "producer",
                        "GET",
                        "/items/{id}",
                        (self.call,),
                        document=document,
                    ),
                    (),
                )

    def test_raw_call_templates_are_not_resolved_source_requests(self):
        call = replace(self.call, path="/items/{id}")
        self.assertEqual(operation_consumers("producer", "GET", "/items/{id}", (call,)), ())

    def test_literal_server_overrides_refs_and_method_specific_competitors(self):
        operation = {"responses": {"200": {"description": "OK"}}, "servers": [{"url": "/"}]}
        document = {
            "servers": [{"url": "/wrong"}],
            "paths": {
                "/items/{id}": {"$ref": "#/components/pathItems/Items"},
                "/items/current": {"post": operation},
            },
            "components": {
                "pathItems": {
                    "Items": {
                        "servers": [{"url": "/also-wrong"}],
                        "get": operation,
                    }
                }
            },
        }
        self.assertEqual(
            len(
                operation_consumers(
                    "producer",
                    "GET",
                    "/items/{id}",
                    (self.call,),
                    document=document,
                )
            ),
            1,
        )
        for path in ("/items/123/", "/wrong/items/123", "/also-wrong/items/123"):
            self.assertEqual(
                operation_consumers(
                    "producer",
                    "GET",
                    "/items/{id}",
                    (replace(self.call, path=path),),
                    document=document,
                ),
                (),
            )

    def test_unresolved_competing_path_refs_abstain(self):
        for value in ({"$ref": "#/missing"}, {"$ref": "#/paths/~1other"}):
            document = {
                "paths": {
                    "/items/{id}": {"get": {"responses": {"200": {"description": "OK"}}}},
                    "/other": value,
                }
            }
            self.assertEqual(
                operation_consumers(
                    "producer",
                    "GET",
                    "/items/{id}",
                    (self.call,),
                    document=document,
                ),
                (),
            )
