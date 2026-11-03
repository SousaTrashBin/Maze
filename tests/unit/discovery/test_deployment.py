"""Selected deployment facts must not turn unknown configuration into known calls."""

import copy
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import _client_url
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import DestinationKind, GatewayRoute, load_context
from orchestrator.core.discovery.resolution import ServiceResolver, expand
from orchestrator.core.discovery.services import Service
from tests.support.deployment import manifest


class DeploymentContextTests(unittest.TestCase):
    def test_deployment_relationships_cannot_claim_application_call_kind(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root)
            data.update(
                {
                    "schema_version": 6,
                    "compose_files": None,
                    "compose_profiles": None,
                    "aliases": [],
                    "relationships": [
                        {
                            "kind": "application_call",
                            "source": "consumer",
                            "destination": None,
                            "file": data["services"][0]["config_files"][0],
                            "status": "established",
                            "resource": None,
                            "reason": None,
                        }
                    ],
                }
            )
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_context(root, path)

    def test_controller_matching_and_constant_rewrite_are_bounded(self):
        from orchestrator.core.discovery.deployment import DeploymentContext, PathRewrite

        exact = GatewayRoute("http://public/api", "api", match="exact")
        capture = GatewayRoute(
            "http://public/api",
            "api",
            rewrites=(PathRewrite("strip_prefix_ci", "/api"),),
            match="insensitive_prefix",
        )
        constant = GatewayRoute(
            "http://public/api",
            "api",
            rewrites=(PathRewrite("replace_path", "/internal"),),
            match="insensitive_startswith",
        )
        context = DeploymentContext(Path("/"), "test", "", (), (), (exact, capture, constant))
        self.assertEqual(context.matching_routes("http://public/API/items"), (capture, constant))
        self.assertEqual(context.matching_routes("http://public/apix"), (constant,))
        self.assertEqual(capture.forward_path("/API"), ("/", None))
        self.assertIsNone(capture.forward_path("/apix")[0])
        self.assertEqual(constant.forward_path("/API/items"), ("/internal", None))

    def test_external_contracts_and_ordered_rewrites(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "function.json").write_text('{"openapi":"3.0.3","paths":{}}')
            path, data = manifest(root)
            data["schema_version"] = 2
            data["routes"] = [
                {
                    "prefix": "http://gateway/api",
                    "destination": None,
                    "contract": {"file": "function.json"},
                    "rewrites": [
                        {"kind": "strip_prefix", "value": "/api"},
                        {"kind": "add_prefix", "value": "/function"},
                    ],
                }
            ]
            path.write_text(json.dumps(data))
            context = load_context(root, path)
            route = context.routes[0]
            self.assertEqual(
                route.forward_path("/api/player/{id}"), ("/function/player/{id}", None)
            )
            self.assertEqual(route.forward_path("/api"), ("/function", None))
            self.assertIsNone(route.forward_path("/api/%2Fplayer")[0])
            self.assertIsNone(
                GatewayRoute("http://gateway/api", None).forward_path("/api/%70layer")[0]
            )
            self.assertIsNone(route.forward_path("/other")[0])
            self.assertIn("function.json", {i.path for i in context.inputs})
            (root / "function.json").write_text('{"openapi":"3.0.3","paths":{"/changed":{}}}')
            self.assertNotEqual(load_context(root, path).fingerprint, context.fingerprint)
            for contract in ({"service": "provider"}, {"file": "function.json"}):
                data["routes"][0]["contract"] = contract
                path.write_text(json.dumps(data))
                self.assertIsNone(load_context(root, path).routes[0].destination)
            data["routes"][0]["rewrites"] = [{"kind": "regex", "value": "/api"}]
            path.write_text(json.dumps(data))
            self.assertIsNone(load_context(root, path).routes[0].forward_path("/api/player")[0])
            for contract in (
                {"service": "missing"},
                {"service": "provider", "file": "function.json"},
                {"file": "../function.json"},
            ):
                data["routes"][0]["contract"] = contract
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    load_context(root, path)

    def test_absence_unknown_environment_and_inline_placeholders(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for environment, expected in (
                ({}, "${MAZE_UNRESOLVED}"),
                ({"PEER_URL": None}, "http://provider:8080/api"),
                ({"PEER_URL": "http://provider:9090/v2"}, "http://provider:9090/v2"),
            ):
                with self.subTest(environment=environment):
                    path, _ = manifest(root, environment=environment)
                    cache = ExtractionCache(root, deployment_context=load_context(root, path))
                    with patch.dict(os.environ, {"PEER_URL": "http://wrong"}):
                        config = read_config(root / "consumer", cache=cache)
                        self.assertEqual(
                            _client_url('configKey="peer"', "RegisterRestClient", config)[0],
                            expected,
                        )
                        self.assertEqual(
                            expand(config, "${INLINE:http://provider}"), "${INLINE:http://provider}"
                        )
                        self.assertEqual(
                            read_config(root / "consumer/src/main/resources", cache=cache), config
                        )
            self.assertNotIn("maze.selected-context", read_config(root / "consumer"))

    def test_quarkus_profile_precedence_conflicts_and_cycles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root)
            config = root / data["services"][0]["config_files"][0]
            config.write_text(
                "peer/mp-rest/url=http://base\n%dev.peer/mp-rest/url=http://dev\n"
                "%prod.peer/mp-rest/url=http://profile\nloop=${other}\nother=${loop}\n"
                "conflict=http://one\nconflict=http://two\n"
            )
            profile = config.with_name("application-prod.properties")
            profile.write_text(
                'peer/mp-rest/url=http://file\nquarkus.rest-client."example.Peer".url=http://file\n'
            )
            data["services"][0]["config_files"].append(profile.relative_to(root).as_posix())
            path.write_text(json.dumps(data))
            cache = ExtractionCache(root, deployment_context=load_context(root, path))
            selected = read_config(root / "consumer", cache=cache)
            self.assertEqual(expand(selected, selected["peer/mp-rest/url"]), "http://file")
            self.assertIn("${", expand(selected, selected["loop"]))
            self.assertIn("${", expand(selected, selected["conflict"]))
            data["services"][0]["environment"] = {
                "PEER_MP_REST_URL": "http://environment",
                "QUARKUS_REST_CLIENT__EXAMPLE_PEER__URL": "http://fqn-environment",
            }
            path.write_text(json.dumps(data))
            cache.deployment_context = load_context(root, path)
            self.assertEqual(
                read_config(root / "consumer", cache=cache)["peer/mp-rest/url"],
                "http://environment",
            )
            self.assertEqual(
                read_config(root / "consumer", cache=cache)["quarkus.rest-client.example.Peer.url"],
                "http://fqn-environment",
            )
            data["services"][0]["environment"]["QUARKUS_CONFIG_LOCATIONS"] = "remote:unknown"
            path.write_text(json.dumps(data))
            cache.deployment_context = load_context(root, path)
            self.assertEqual(
                read_config(root / "consumer", cache=cache)["maze.unsupported-config"], "true"
            )

    def test_spring_profile_yaml_and_unsupported_imports(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root, framework="spring")
            config = root / "consumer/src/main/resources/application.yaml"
            config.write_text(
                "peer:\n  url: http://base\n---\nspring:\n  config:\n    activate:\n      on-profile: prod\npeer:\n  url: http://provider\n"
            )
            data["services"][0]["config_files"] = [config.relative_to(root).as_posix()]
            path.write_text(json.dumps(data))
            cache = ExtractionCache(root, deployment_context=load_context(root, path))
            self.assertEqual(
                read_config(root / "consumer", cache=cache)["peer.url"], "http://provider"
            )
            config.write_text(
                config.read_text() + "---\nspring:\n  config:\n    import: configserver:remote\n"
            )
            cache.deployment_context = load_context(root, path)
            resolver = ServiceResolver(
                {"consumer": read_config(root / "consumer", cache=cache), "provider": {}},
                cache=cache,
            )
            self.assertEqual(resolver.resolve("consumer", "http://provider"), "provider")
            self.assertIsNone(resolver.resolve("consumer", "${peer.url}"))
            config.write_text("peer:\n  url: http://one\n  url: http://two\n")
            with self.assertRaisesRegex(ValueError, "duplicate keys"):
                load_context(root, path)

    def test_routes_aliases_and_external_classification(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(
                root,
                routes=[
                    {"prefix": "http://gateway/api", "destination": "provider"},
                    {"prefix": "https://riot.example", "destination": None},
                ],
            )
            cache = ExtractionCache(root, deployment_context=load_context(root, path))
            cache.java_services = (Service("consumer", "consumer"), Service("provider", "provider"))
            resolver = ServiceResolver(
                {"consumer": read_config(root / "consumer", cache=cache), "provider": {}},
                cache=cache,
            )
            self.assertEqual(resolver.resolve("consumer", "http://gateway/api/players"), "provider")
            for url in (
                "http://gateway/api-other",
                "http://gateway:8080/api",
                "https://gateway/api",
            ):
                self.assertIsNone(resolver.resolve("consumer", url))
            self.assertEqual(
                resolver.destination_kind("consumer", "https://riot.example/matches", None),
                DestinationKind.EXTERNAL,
            )
            self.assertIsNone(resolver.resolve("consumer", "https://riot.example/matches"))
            data["routes"].append({"prefix": "http://gateway/api", "destination": None})
            path.write_text(json.dumps(data))
            cache.deployment_context = load_context(root, path)
            self.assertIsNone(resolver.resolve("consumer", "http://gateway/api"))
            self.assertEqual(
                resolver.destination_kind("consumer", "http://gateway/api", None),
                DestinationKind.UNKNOWN,
            )
            collision = ServiceResolver(
                {"consumer": {}, "provider": {}, "provider-service": {}},
                aliases={"provider": {"provider-service"}},
                cache=cache,
            )
            self.assertIsNone(collision.resolve("consumer", "http://provider"))
            plain = ServiceResolver({"consumer": {}, "provider": {}}, cache=cache)
            self.assertEqual(plain.resolve("consumer", "http://provider/api/{id}"), "provider")

    def test_fingerprints_metadata_and_path_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root, environment={"SECRET_VALUE": "private-value"})
            context = load_context(root, path)
            self.assertEqual(load_context(root, Path(temporary) / path.name), context)
            self.assertNotIn("private-value", json.dumps(context.metadata()))
            load_context(root, path)
            (root / "deployment.yaml").write_text("selected: changed\n")
            self.assertNotEqual(load_context(root, path).fingerprint, context.fingerprint)
            for mutation in (
                lambda d: d["sources"].append("../outside"),
                lambda d: d["services"][0]["config_files"].append(
                    "provider/application.properties"
                ),
                lambda d: d["routes"].append(
                    {"prefix": "http://user:password@host", "destination": None}
                ),
                lambda d: d["services"][0].update(profile="prod,dev"),
            ):
                bad = copy.deepcopy(data)
                mutation(bad)
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    load_context(root, path)
            path.write_text(json.dumps(data))
            (root / "link.yaml").symlink_to(root / "deployment.yaml")
            data["sources"] = ["link.yaml"]
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_context(root, path)

    def test_configuration_cache_uses_complete_context_and_returns_isolated_values(self):
        from orchestrator.core.discovery.config import selected_config

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, _ = manifest(root, environment={"PEER_URL": "http://first"})
            source = root / "consumer/src/main/resources/application.properties"
            source.write_text(source.read_text() + "%prod.marker=prod\n%dev.marker=dev\n")
            first = load_context(root, path)
            second_service = replace(
                first.services[0], environment=(("PEER_URL", "http://second"),)
            )
            second = replace(first, services=(second_service, *first.services[1:]))
            self.assertEqual(first.fingerprint, second.fingerprint)
            dev = replace(
                second, services=(replace(second_service, profile="dev"), *second.services[1:])
            )
            enriched = replace(
                second, routes=(*second.routes, GatewayRoute("http://new-gateway", None))
            )
            self.assertEqual(enriched.fingerprint, second.fingerprint)
            cache = ExtractionCache(root, configurations={})
            directory = root / "consumer"
            unselected = read_config(directory, cache=cache)
            self.assertNotIn("marker", unselected)
            with patch(
                "orchestrator.core.discovery.config.selected_config", wraps=selected_config
            ) as select:
                cache.deployment_context = first
                values = read_config(directory, cache=cache)
                self.assertEqual(values["peer/mp-rest/url"], "http://first")
                self.assertEqual(values["marker"], "prod")
                values["peer/mp-rest/url"] = "caller mutation"
                self.assertEqual(
                    read_config(directory, cache=cache)["peer/mp-rest/url"], "http://first"
                )
                self.assertEqual(select.call_count, 1)
                cache.deployment_context = second
                self.assertEqual(
                    read_config(directory, cache=cache)["peer/mp-rest/url"], "http://second"
                )
                cache.deployment_context = dev
                self.assertEqual(read_config(directory, cache=cache)["marker"], "dev")
                cache.deployment_context = enriched
                self.assertEqual(
                    read_config(directory, cache=cache)["peer/mp-rest/url"], "http://second"
                )
                self.assertEqual(select.call_count, 4)
                cache.deployment_context = first
                self.assertEqual(
                    read_config(directory, cache=cache)["peer/mp-rest/url"], "http://first"
                )
                self.assertEqual(select.call_count, 4)
                other = ExtractionCache(root, deployment_context=first, configurations={})
                self.assertEqual(read_config(directory, cache=other)["marker"], "prod")
                self.assertEqual(select.call_count, 5)
            with self.assertRaises(TypeError):
                cache.configurations[("consumer", first)]["marker"] = "changed"
            cache.deployment_context = None
            self.assertEqual(read_config(directory, cache=cache), unselected)

    def test_configuration_cache_does_not_hide_failures_or_change_standalone_freshness(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "application.yaml"
            source.write_text("value: original\n")
            cache = ExtractionCache(root, configurations={})
            values = read_config(root, cache=cache)
            values["value"] = "caller mutation"
            self.assertEqual(read_config(root, cache=cache)["value"], "original")
            source.write_text("value: changed\n")
            self.assertEqual(read_config(root)["value"], "changed")
            self.assertEqual(read_config(root, cache=ExtractionCache(root))["value"], "changed")
            sibling = root / "sibling"
            sibling.mkdir()
            broken = sibling / "application.yaml"
            broken.write_text("value: [invalid")
            with self.assertRaises(ValueError):
                read_config(sibling, cache=cache)
            self.assertNotIn(("sibling", None), cache.configurations)
            broken.write_text("value: sibling\n")
            self.assertEqual(read_config(sibling, cache=cache)["value"], "sibling")
            self.assertEqual(read_config(root, cache=cache)["value"], "original")
