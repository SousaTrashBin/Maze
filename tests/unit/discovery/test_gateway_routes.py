"""Gateway declarations retain routing evidence without becoming application calls."""

import unittest


class GatewayRouteTests(unittest.TestCase):
    def test_declared_gateway_without_recoverable_routes_has_an_explicit_gap(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from orchestrator.core.discovery.deployment import DeploymentContext, ServiceContext
        from orchestrator.core.discovery.gateway import gateway_inventory
        from orchestrator.core.discovery.services import Service

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            resources = root / "src/main/resources"
            resources.mkdir(parents=True)
            (resources / "application.properties").write_text("spring.application.name=gateway\n")
            (root / "pom.xml").write_text(
                "<project><artifactId>gateway</artifactId><dependencies><dependency><groupId>org.springframework.cloud</groupId><artifactId>spring-cloud-starter-gateway</artifactId></dependency></dependencies></project>"
            )
            context = DeploymentContext(
                root,
                "fixture",
                "",
                (),
                (
                    ServiceContext(
                        ".", "spring", "default", ("src/main/resources/application.properties",), ()
                    ),
                ),
                (),
            )
            result = gateway_inventory(root, (Service("gateway", "."),), context)
            self.assertFalse(result.routes)
            self.assertEqual(result.relationships[0].status.value, "unresolved")
            self.assertEqual(result.relationships[0].kind.value, "routing")

    def test_long_form_filters_and_invalid_uris_keep_bounded_results(self):
        from orchestrator.core.discovery.gateway import configured_routes

        prefix = "spring.cloud.gateway.server.webflux.routes[0]"
        config = {
            prefix + ".uri": "http://payments",
            prefix + ".predicates[0].name": "Path",
            prefix + ".predicates[0].args.patterns[0]": "/items/**",
            prefix + ".filters[0].name": "SetPath",
            prefix + ".filters[0].args.template": "/canonical",
        }
        route = configured_routes("gateway", config, "gateway/application.yaml")[0]
        self.assertFalse(route.limits)
        self.assertEqual(route.rewrites[0].kind, "replace_path")
        for value in (
            "http://[",
            "http://payments:99999",
            "http://secret:password@payments",
            "lb://payments/base",
        ):
            with self.subTest(uri=value):
                unknown = configured_routes(
                    "gateway", config | {prefix + ".uri": value}, "gateway/application.yaml"
                )[0]
                self.assertIn("gateway_destination_unsupported", unknown.limits)

    def test_path_predicates_and_segment_stripping_preserve_filter_order(self):
        from orchestrator.core.discovery.gateway import configured_routes

        facts = configured_routes(
            "gateway",
            {
                "spring.cloud.gateway.routes[0].uri": "lb://payments",
                "spring.cloud.gateway.routes[0].predicates[0]": "Path=/api/payments/**",
                "spring.cloud.gateway.routes[0].filters[0]": "StripPrefix=2",
                "spring.cloud.gateway.routes[0].filters[1]": "PrefixPath=/internal",
            },
            "gateway/application.yaml",
        )
        self.assertEqual(len(facts), 1)
        route = facts[0]
        self.assertEqual(route.prefix, "/api/payments")
        self.assertFalse(route.limits)
        self.assertEqual(route.rewrites[0].value, "2")
        from orchestrator.core.discovery.deployment import GatewayRoute

        selected = GatewayRoute(
            route.prefix, "payments", rewrites=route.rewrites, gateway="gateway"
        )
        self.assertEqual(
            selected.forward_path("/api/payments/owners/7"), ("/internal/owners/7", None)
        )

    def test_unsupported_predicates_and_filters_remain_local(self):
        from orchestrator.core.discovery.gateway import configured_routes

        facts = configured_routes(
            "gateway",
            {
                "spring.cloud.gateway.routes[0].uri": "lb://payments",
                "spring.cloud.gateway.routes[0].predicates[0]": "Path=/api/**",
                "spring.cloud.gateway.routes[0].filters[0]": "RequestHeaderToRequestUri=X-Target",
                "spring.cloud.gateway.routes[1].uri": "lb://inventory",
                "spring.cloud.gateway.routes[1].predicates[0]": "Path=/items/**",
                "spring.cloud.gateway.routes[1].predicates[1]": "Method=GET",
            },
            "gateway/application.properties",
        )
        self.assertIn("gateway_filter_unsupported", facts[0].limits)
        self.assertIn("gateway_predicate_unsupported", facts[1].limits)

    def test_yaml_lists_reach_the_configuration_boundary(self):
        from orchestrator.core.discovery.config import configuration_documents

        documents, _, _ = configuration_documents(
            "spring:\n  cloud:\n    gateway:\n      routes:\n      - id: payments\n        uri: lb://payments\n        predicates: [Path=/api/**]\n        filters: [StripPrefix=1]\n",
            ".yaml",
        )
        self.assertEqual(documents[0]["spring.cloud.gateway.routes[0].filters[0]"], "StripPrefix=1")
