"""Real-engine agreement and portable artifacts for explicit deployment contexts."""

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.deployment import DestinationKind
from orchestrator.core.openapi_generation import ContractSource
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation import PreparedAnalysis, fingerprint, prepare
from tests.integration.test_code2dfd import subject
from tests.support import require_semgrep, tool_environment


class DeploymentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_context_engine_agreement_relocation_and_tampering(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            subject(root)
            (root / "consumer/src/main/resources/application.properties").write_text(
                "quarkus.application.name=consumer\n"
                "peer/mp-rest/url=${PEER_URL:http://provider:8080/api}\n"
                "%dev.peer/mp-rest/url=http://incorrect\n"
            )
            (root / "provider/src/main/java/Peer.java").write_text(
                "package example;\nimport org.springframework.cloud.openfeign.FeignClient;\n"
                '@FeignClient(name="peer", url="${PEER_URL}")\n'
                "public interface Peer { String fetch(); }\n"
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
            internal = await prepare(root, use_code2dfd=True, deployment_manifest=paths[0])
            external = await prepare(root, use_code2dfd=True, deployment_manifest=paths[1])
            self.assertEqual(fingerprint(root), before)
            self.assertNotEqual(internal.preparation_fingerprint, external.preparation_fingerprint)
            for prepared, expected in (
                (internal, DestinationKind.INTERNAL),
                (external, DestinationKind.EXTERNAL),
            ):
                facts = prepared.model.architecture
                assert facts is not None
                bindings = {
                    (b.source, b.file, b.line): (b.destination, b.destination_kind)
                    for b in prepared.model.rest.clients
                }
                flows = {
                    (f.source, f.file, f.line): (f.destination, f.destination_kind)
                    for f in facts.flows
                    if f.kind == "HTTP"
                }
                self.assertEqual(bindings, flows)
                self.assertEqual(
                    next(
                        b for b in prepared.model.rest.clients if b.source == "consumer"
                    ).destination_kind,
                    expected,
                )
                self.assertTrue(all(f.resolution_detail for f in facts.flows if f.kind == "HTTP"))
                serialized = json.dumps(prepared.to_dict())
                self.assertNotIn("secret-never-export", serialized)
                self.assertNotIn("http://gateway", serialized)
                prepared.save(base / prepared.cache.deployment_context.name)
            shutil.copytree(root, base / "relocated")
            loaded = PreparedAnalysis.load(base / "external", base / "relocated")
            self.assertEqual(loaded.preparation_fingerprint, external.preparation_fingerprint)
            with patch(
                "orchestrator.core.topology.extract_code2dfd",
                side_effect=AssertionError("No rerun"),
            ):
                report = await analyze(loaded, Pillar.LOGICAL)
            self.assertEqual(report.deployment_context_name, "external")
            self.assertEqual(
                report.deployment_context_fingerprint, loaded.cache.deployment_context.fingerprint
            )
            damaged = replace(loaded.model.architecture, context_fingerprint="0" * 64)
            with self.assertRaises(ValueError):
                replace(loaded, model=replace(loaded.model, architecture=damaged)).verify()
            damaged_rest = replace(
                loaded.model.rest,
                clients=tuple(
                    replace(b, resolution_detail="Changed binding")
                    for b in loaded.model.rest.clients
                ),
            )
            with self.assertRaisesRegex(ValueError, "binding evidence disagree"):
                replace(loaded, model=replace(loaded.model, rest=damaged_rest)).verify()
            (base / "relocated/deployment.yaml").write_text("reviewed: changed\n")
            with self.assertRaises(ValueError):
                PreparedAnalysis.load(base / "external", base / "relocated")

    async def test_provider_profile_mismatch_fails_before_scanning(self):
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
            with patch(
                "orchestrator.pipeline.preparation.run_semgrep",
                side_effect=AssertionError("No scans"),
            ):
                with self.assertRaisesRegex(ValueError, "profile selections disagree"):
                    await prepare(
                        root,
                        deployment_manifest=deployment,
                        generation_manifest=generation,
                        contract_source=ContractSource.GENERATED,
                    )
