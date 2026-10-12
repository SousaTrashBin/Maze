"""Selected deployment facts must not turn unknown configuration into known calls."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.config import read_config
from orchestrator.core.deployment import DestinationKind, GatewayRoute, load_context
from orchestrator.core.resolution import ServiceResolver, expand
from orchestrator.core.rest import _client_url, extract_rest
from orchestrator.core.services import Service


def manifest(root: Path, *, framework="quarkus", environment=None, routes=None):
    directory = root / "consumer/src/main/resources"
    directory.mkdir(parents=True, exist_ok=True)
    (root / "provider").mkdir(exist_ok=True)
    config = directory / "application.properties"
    if not config.exists():
        config.write_text("peer/mp-rest/url=${PEER_URL:http://provider:8080/api}\n")
    source = root / "deployment.yaml"
    source.write_text("selected: prod\n")
    data = {
        "schema_version": 1,
        "name": "compose-prod",
        "sources": ["deployment.yaml"],
        "services": [
            {
                "root": "consumer",
                "framework": framework,
                "profile": "prod",
                "config_files": [config.relative_to(root).as_posix()],
                "environment": environment or {},
            },
            {
                "root": "provider",
                "framework": framework,
                "profile": "prod",
                "config_files": ["provider/application.properties"],
                "environment": {},
            },
        ],
        "routes": routes or [],
    }
    (root / "provider/application.properties").write_text("quarkus.application.name=provider\n")
    path = root / "maze-context.json"
    path.write_text(json.dumps(data))
    return path, data


class DeploymentContextTests(unittest.TestCase):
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
            with self.assertRaises(ValueError):
                context.verify()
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

    def test_external_binding_ambiguity_and_unsupported_rewrites_keep_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root)
            data["schema_version"] = 2
            java = root / "consumer/Peer.java"
            java.write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://gateway/api") '
                'interface Peer { @GET @Path("/playe/{id}") String get(); }'
            )
            route = {
                "prefix": "http://gateway/api",
                "destination": None,
                "contract": {"service": "provider"},
                "rewrites": [{"kind": "add_prefix", "value": "/function"}],
            }
            for routes, expected_owner, expected_path, reason in (
                ([route], "provider", "/function/api/playe/{id}", "explicitly selected"),
                ([{**route, "contract": None}], None, "/function/api/playe/{id}", "no reviewed"),
                (
                    [{**route, "rewrites": [{"kind": "regex", "value": "/function"}]}],
                    None,
                    None,
                    "unsupported",
                ),
                ([route, {**route, "contract": None}], None, None, "disagree"),
                ([{**route, "prefix": "http://gateway/other"}], None, None, "No reviewed"),
            ):
                with self.subTest(reason=reason):
                    data["routes"] = routes
                    path.write_text(json.dumps(data))
                    cache = ExtractionCache(root, deployment_context=load_context(root, path))
                    cache.java_services = (
                        Service("consumer", "consumer"),
                        Service("provider", "provider"),
                    )
                    with extraction_scope(cache):
                        call = extract_rest(root, cache.java_services).operations[0]
                    self.assertIsNone(call.destination)
                    self.assertEqual(call.path, "/api/playe/{id}")
                    self.assertEqual(call.contract_owner, expected_owner)
                    self.assertEqual(call.contract_path, expected_path)
                    self.assertIn(reason, call.contract_detail)

    def test_absence_unknown_environment_and_inline_placeholders(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for environment, expected in (
                ({}, "${PEER_URL:http://provider:8080/api}"),
                ({"PEER_URL": None}, "http://provider:8080/api"),
                ({"PEER_URL": "http://provider:9090/v2"}, "http://provider:9090/v2"),
            ):
                with self.subTest(environment=environment):
                    path, _ = manifest(root, environment=environment)
                    cache = ExtractionCache(root, deployment_context=load_context(root, path))
                    with (
                        extraction_scope(cache),
                        patch.dict(os.environ, {"PEER_URL": "http://wrong"}),
                    ):
                        config = read_config(root / "consumer")
                        self.assertEqual(
                            _client_url('configKey="peer"', "RegisterRestClient", config)[0],
                            expected,
                        )
                        self.assertEqual(
                            expand(config, "${INLINE:http://provider}"), "${INLINE:http://provider}"
                        )
                        self.assertEqual(read_config(root / "consumer/src/main/resources"), config)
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
            with extraction_scope(cache):
                selected = read_config(root / "consumer")
                self.assertEqual(expand(selected, selected["peer/mp-rest/url"]), "http://file")
                self.assertIn("${", expand(selected, selected["loop"]))
                self.assertIn("${", expand(selected, selected["conflict"]))
            data["services"][0]["environment"] = {
                "PEER_MP_REST_URL": "http://environment",
                "QUARKUS_REST_CLIENT__EXAMPLE_PEER__URL": "http://fqn-environment",
            }
            path.write_text(json.dumps(data))
            cache.deployment_context = load_context(root, path)
            with extraction_scope(cache):
                self.assertEqual(
                    read_config(root / "consumer")["peer/mp-rest/url"], "http://environment"
                )
                self.assertEqual(
                    read_config(root / "consumer")["quarkus.rest-client.example.Peer.url"],
                    "http://fqn-environment",
                )
            data["services"][0]["environment"]["QUARKUS_CONFIG_LOCATIONS"] = "remote:unknown"
            path.write_text(json.dumps(data))
            cache.deployment_context = load_context(root, path)
            with extraction_scope(cache):
                self.assertEqual(read_config(root / "consumer")["maze.unsupported-config"], "true")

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
            with extraction_scope(cache):
                self.assertEqual(read_config(root / "consumer")["peer.url"], "http://provider")
            config.write_text(
                config.read_text() + "---\nspring:\n  config:\n    import: configserver:remote\n"
            )
            cache.deployment_context = load_context(root, path)
            with extraction_scope(cache):
                resolver = ServiceResolver(
                    {"consumer": read_config(root / "consumer"), "provider": {}}
                )
                self.assertIsNone(resolver.resolve("consumer", "http://provider"))
            config.write_text("peer:\n  url: http://one\n  url: http://two\n")
            cache.deployment_context = load_context(root, path)
            with extraction_scope(cache), self.assertRaisesRegex(ValueError, "duplicate keys"):
                read_config(root / "consumer")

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
            with extraction_scope(cache):
                resolver = ServiceResolver(
                    {"consumer": read_config(root / "consumer"), "provider": {}}
                )
                self.assertEqual(
                    resolver.resolve("consumer", "http://gateway/api/players"), "provider"
                )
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
            with extraction_scope(cache):
                self.assertIsNone(resolver.resolve("consumer", "http://gateway/api"))
                self.assertEqual(
                    resolver.destination_kind("consumer", "http://gateway/api", None),
                    DestinationKind.UNKNOWN,
                )
            collision = ServiceResolver(
                {"consumer": {}, "provider": {}, "provider-service": {}},
                aliases={"provider": {"provider-service"}},
            )
            self.assertIsNone(collision.resolve("consumer", "http://provider"))
            plain = ServiceResolver({"consumer": {}, "provider": {}})
            self.assertEqual(plain.resolve("consumer", "http://provider/api/{id}"), "provider")

    def test_fingerprints_metadata_and_path_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root, environment={"SECRET_VALUE": "private-value"})
            context = load_context(root, path)
            self.assertEqual(load_context(root, Path(temporary) / path.name), context)
            self.assertNotIn("private-value", json.dumps(context.metadata()))
            context.verify()
            (root / "deployment.yaml").write_text("selected: changed\n")
            with self.assertRaises(ValueError):
                context.verify()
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
