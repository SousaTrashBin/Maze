"""Service spelling conventions must not merge identities or rewrite addresses."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.discovery.resolution import ServiceResolver, service_alias_key


class ServiceNamingTests(unittest.TestCase):
    def test_case_separator_variants_resolve_to_original_owner(self):
        resolver = ServiceResolver(
            {"caller": {}, "micro_service_name": {"spring.application.name": "MicroServiceName"}},
            aliases={"micro-service-name": {"micro_service_name"}},
        )
        for name in (
            "MicroServiceName",
            "micro_service_name",
            "micro-service-name",
            "MICRO_SERVICE_NAME",
        ):
            self.assertEqual(resolver.resolve("caller", name), "micro_service_name")
            self.assertEqual(
                resolver.resolve("caller", f"http://{name}:8080/items"), "micro_service_name"
            )
        self.assertEqual(service_alias_key("api.example-host.com"), "api.example-host.com")
        self.assertEqual(service_alias_key("group/service_name"), "group/service_name")
        self.assertIsNone(resolver.resolve("caller", "https://micro-service-name.example.com"))
        self.assertIsNone(resolver.resolve("caller", "${micro_service_name}"))

        dynamic = ServiceResolver(
            {"caller": {}, "local": {"spring.application.name": "${SERVICE_NAME}"}}
        )
        self.assertIsNone(dynamic.resolve("caller", "http://${SERVICE_NAME}/items"))
        self.assertFalse(dynamic.candidates("${SERVICE_NAME}"))

    def test_normalized_collisions_and_external_aliases_remain_unresolved(self):
        resolver = ServiceResolver({"caller": {}, "payment_service": {}, "PaymentService": {}})
        for name in ("payment_service", "PaymentService", "payment-service"):
            self.assertIsNone(resolver.resolve("caller", name))
        blocked = ServiceResolver(
            {"caller": {}, "payments": {}}, blocked_aliases=frozenset({"PaymentsService"})
        )
        self.assertIsNone(blocked.resolve("caller", "PaymentsService"))
        self.assertIsNone(blocked.resolve("caller", "payments_service"))
        self.assertIsNone(blocked.resolve("caller", "payments"))
        # Supplying aliases must not mutate the caller's dictionary or sets.
        aliases = {"PAYMENTS_API": {"payments"}}
        mapped = ServiceResolver({"caller": {}, "payments": {}}, aliases=aliases)
        self.assertEqual(mapped.resolve("caller", "payments-api"), "payments")
        self.assertEqual(aliases, {"PAYMENTS_API": {"payments"}})

    def test_suffix_fallback_is_case_invariant_for_names_and_url_hosts(self):
        resolver = ServiceResolver({"caller": {}, "PaymentService": {}})
        collision = ServiceResolver({"caller": {}, "PaymentService": {}, "payment_api": {}})
        blocked = ServiceResolver(
            {"caller": {}, "PaymentService": {}},
            blocked_aliases=frozenset({"PAYMENT_CLIENT"}),
        )
        for name in (
            "PaymentClient",
            "paymentclient",
            "PAYMENTCLIENT",
            "pAyMeNtClIeNt",
            "payment_client",
            "PAYMENT-CLIENT",
        ):
            for value in (name, f"http://{name}/items"):
                with self.subTest(value=value):
                    self.assertEqual(resolver.resolve("caller", value), "PaymentService")
                    self.assertIsNone(collision.resolve("caller", value))
                    self.assertIsNone(blocked.resolve("caller", value))
        self.assertIsNone(resolver.resolve("caller", "http://paymentclient.example.com/items"))

    def test_generated_contract_prefixes_follow_the_same_collision_rule(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = root / "payment_service"
            service.mkdir()
            (service / "package.json").write_text("{}")
            generated = root / "docs/generated"
            generated.mkdir(parents=True)
            spec = {"openapi": "3.0.3", "paths": {"/items": {"get": {}}}}
            (generated / "PaymentService_openapi.json").write_text(json.dumps(spec))
            self.assertEqual(OpenApiSpecRepository().load(root), {"payment_service": spec})
            other = root / "PaymentService"
            other.mkdir()
            (other / "package.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Ambiguous generated contract"):
                OpenApiSpecRepository().load(root)
