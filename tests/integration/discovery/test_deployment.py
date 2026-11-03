"""Real-engine agreement and offline facts for explicit deployment contexts."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import rest_facts
from orchestrator.core.discovery.deployment import DestinationKind, load_context
from orchestrator.core.source import source_identity as fingerprint
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from tests.support.applications import code2dfd_subject as subject
from tests.support.deployment import manifest
from tests.support.environment import require_semgrep, tool_environment


class DeploymentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_external_generated_contracts_check_both_frameworks_without_internal_edges(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            subject(root)
            (root / "deployment.yaml").write_text("reviewed: serverless\n")
            (root / "consumer/src/main/resources/application.properties").write_text(
                "quarkus.application.name=consumer\npeer/mp-rest/url=${PEER_URL}\n"
            )
            (root / "consumer/src/main/java/Peer.java").write_text(
                'package example;\nimport jakarta.ws.rs.*;\nimport org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n@RegisterRestClient(configKey="peer") public interface Peer {\n@GET @Path("/player/{id}") String good(@PathParam("id") String id);\n@GET @Path("/playe/{id}") String bad(@PathParam("id") String id);\n}\n'
            )
            (root / "provider/src/main/java/Peer.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.*;\nimport org.springframework.cloud.openfeign.FeignClient;\n@FeignClient(name="remote", url="${PEER_URL}") public interface Peer {\n@GetMapping("/player/{id}") String good(@PathVariable("id") String id);\n@GetMapping("/playe/{id}") String bad(@PathVariable("id") String id);\n}\n'
            )
            (root / "provider/src/main/java/Players.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.*;\n@RestController public class Players {\n@GetMapping("/player/{id}") public String get(@PathVariable("id") String id) { throw new IllegalStateException("Target must not execute"); }\n}\n'
            )
            (root / "provider/src/main/resources/application.properties").write_text(
                "spring.application.name=provider\nserver.servlet.context-path=/function\n"
            )
            context = root / "maze-context.json"
            context.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "name": "serverless",
                        "sources": ["deployment.yaml"],
                        "services": [
                            {
                                "root": service,
                                "framework": framework,
                                "profile": "prod",
                                "config_files": [
                                    f"{service}/src/main/resources/application.properties"
                                ],
                                "environment": {"PEER_URL": "http://gateway/api"},
                            }
                            for service, framework in (
                                ("consumer", "quarkus"),
                                ("provider", "spring"),
                            )
                        ],
                        "routes": [
                            {
                                "prefix": "http://gateway/api",
                                "destination": None,
                                "contract": {"service": "provider"},
                                "rewrites": [
                                    {"kind": "strip_prefix", "value": "/api"},
                                    {"kind": "add_prefix", "value": "/function"},
                                ],
                            }
                        ],
                    }
                )
            )
            prepared = await build_application_model(root, deployment_context=context)
            self.assertEqual(len(prepared.rest.operations), 4)
            for call in prepared.rest.operations:
                self.assertIsNone(call.destination)
                self.assertEqual(call.contract_owner, "provider")
                self.assertTrue(call.contract_path.startswith("/function/"))
            self.assertTrue(
                all(
                    b.destination_kind is DestinationKind.EXTERNAL and b.destination is None
                    for b in prepared.rest.clients
                )
            )
            self.assertTrue(
                all(f.destination is None for f in prepared.architecture.flows if f.kind == "HTTP")
            )
            report = await analyze(prepared, Pillar.LOGICAL)
            result = next(
                r for r in report.analysis.results if r.check_id == "contract.rest_compatibility"
            )
            self.assertEqual(len(result.violations), 2)
            self.assertTrue(all("/function/playe/{id}" in v.issue for v in result.violations))
            self.assertEqual(
                {
                    e.value
                    for v in result.violations
                    for e in v.presentation.entities
                    if e.label == "Public request"
                },
                {"GET /api/playe/{id}"},
            )
            self.assertNotIn(
                "http://gateway", json.dumps((await analyze(prepared, Pillar.LOGICAL)).to_dict())
            )
            expected = report.to_dict()
            shutil.rmtree(root)
            with patch(
                "orchestrator.core.communication.topology.extract_code2dfd",
                side_effect=AssertionError("Use captured facts after source removal"),
            ):
                offline_report = await analyze(prepared, Pillar.LOGICAL)
            self.assertEqual(offline_report.to_dict(), expected)

    async def test_selected_context_engine_agreement_and_offline_isolation(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            subject(root)
            (root / "consumer/src/main/resources/application.properties").write_text(
                "quarkus.application.name=consumer\npeer/mp-rest/url=${PEER_URL:http://provider:8080/api}\n%dev.peer/mp-rest/url=http://incorrect\n"
            )
            (root / "provider/src/main/java/Peer.java").write_text(
                'package example;\nimport org.springframework.cloud.openfeign.FeignClient;\n@FeignClient(name="peer", url="${PEER_URL}")\npublic interface Peer { String fetch(); }\n'
            )
            (root / "deployment.yaml").write_text("reviewed: deployment-input\n")
            paths = []
            for name, env in (
                ("internal", {"PEER_URL": None}),
                ("external", {"PEER_URL": "http://gateway/api"}),
            ):
                data = {
                    "schema_version": 1,
                    "name": name,
                    "sources": ["deployment.yaml"],
                    "services": [
                        {
                            "root": service,
                            "framework": framework,
                            "profile": "prod",
                            "config_files": [
                                f"{service}/src/main/resources/application.properties"
                            ],
                            "environment": {
                                **environment,
                                "PRIVATE_TEST_VALUE": "secret-never-export",
                            },
                        }
                        for service, framework, environment in (
                            ("consumer", "quarkus", env),
                            ("provider", "spring", {"PEER_URL": "http://consumer"}),
                        )
                    ],
                    "routes": [{"prefix": "http://gateway/api", "destination": None}],
                }
                path = root / f"maze-{name}.json"
                path.write_text(json.dumps(data))
                paths.append(path)
            before = fingerprint(root)
            internal = await build_application_model(root, deployment_context=paths[0])
            external = await build_application_model(root, deployment_context=paths[1])
            self.assertEqual(fingerprint(root), before)
            reports = []
            for prepared, expected in (
                (internal, DestinationKind.INTERNAL),
                (external, DestinationKind.EXTERNAL),
            ):
                facts = prepared.architecture
                assert facts is not None
                bindings = {
                    (b.source, b.file, b.line): (b.destination, b.destination_kind)
                    for b in prepared.rest.clients
                }
                flows = {
                    (f.source, f.file, f.line): (f.destination, f.destination_kind)
                    for f in facts.flows
                    if f.kind == "HTTP"
                }
                self.assertEqual(bindings, flows)
                self.assertEqual(
                    next(
                        b for b in prepared.rest.clients if b.source == "consumer"
                    ).destination_kind,
                    expected,
                )
                self.assertTrue(all(f.resolution_detail for f in facts.flows if f.kind == "HTTP"))
                report = (await analyze(prepared, Pillar.LOGICAL)).to_dict()
                reports.append((prepared, report))
                serialized = json.dumps(report)
                self.assertNotIn("secret-never-export", serialized)
                self.assertNotIn("http://gateway", serialized)
            shutil.rmtree(root)
            with patch(
                "orchestrator.core.communication.topology.extract_code2dfd",
                side_effect=AssertionError("Use each selected context's captured facts"),
            ):
                for model, expected_report in reports:
                    self.assertEqual(
                        (await analyze(model, Pillar.LOGICAL)).to_dict(), expected_report
                    )
            self.assertEqual(internal.deployment.name, "internal")
            self.assertEqual(external.deployment.name, "external")

    async def test_unused_generation_manifest_does_not_override_selected_source_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            (root / "deployment.yaml").write_text("reviewed: deployment-input\n")
            deployment = root / "maze-context.json"
            deployment.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "prod",
                        "sources": ["deployment.yaml"],
                        "services": [
                            {
                                "root": service,
                                "framework": framework,
                                "profile": "prod",
                                "config_files": [
                                    f"{service}/src/main/resources/application.properties"
                                ],
                                "environment": {},
                            }
                            for service, framework in (
                                ("consumer", "quarkus"),
                                ("provider", "spring"),
                            )
                        ],
                        "routes": [],
                    }
                )
            )
            generation = root / "maze-autooas.json"
            generation.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "services": {
                            "consumer": {
                                "generator": "autooas",
                                "framework": "quarkus",
                                "sources": ["consumer/src/main/java"],
                                "preparation": "source only",
                                "context_path": "/",
                                "profile": "dev",
                            }
                        },
                    }
                )
            )
            model = await build_application_model(root, deployment_context=deployment)
            self.assertEqual({item.profile for item in model.deployment.services}, {"prod"})
            self.assertFalse(model.ingestion_failures)
            self.assertFalse(list(root.rglob("*.class")))


class ExternalBindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_external_binding_ambiguity_and_unsupported_rewrites_keep_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path, data = manifest(root)
            for service in ("consumer", "provider"):
                (root / service / "pom.xml").write_text(
                    f"<project><modelVersion>4.0.0</modelVersion><groupId>test</groupId><artifactId>{service}</artifactId><version>1</version></project>"
                )
            data["schema_version"] = 2
            java = root / "consumer/Peer.java"
            java.write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://gateway/api") interface Peer { @GET @Path("/playe/{id}") String get(); }'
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
                    call = (await rest_facts(root, cache=cache)).operations[0]
                    self.assertIsNone(call.destination)
                    self.assertEqual(call.path, "/api/playe/{id}")
                    self.assertEqual(call.contract_owner, expected_owner)
                    self.assertEqual(call.contract_path, expected_path)
                    self.assertIn(reason, call.contract_detail)
