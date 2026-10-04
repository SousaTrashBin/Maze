"""Regression coverage for audit fixes; run with unittest, no target execution."""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import networkx as nx

from orchestrator.core.models import AnalysisStatus, Severity
from orchestrator.core.scanner import ScanError, SemgrepFinding, SemgrepScan, run_semgrep
from orchestrator.logical_analysis.contract_analysis.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contract_analysis.grpc_schema import GrpcSchemaValidator
from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contract_analysis.openapi_schema import OpenApiSchemaValidator
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from orchestrator.logical_analysis.graph_analysis.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.graph_analysis.message_chains import MessageChainsValidator
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)


class AuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    async def test_scanner_fails_closed(self):
        for code, output in [
            (2, b'{"results": []}'),
            (0, b"bad"),
            (0, b'{"results": [], "errors": [{"message":"parse"}]}'),
        ]:
            process = AsyncMock()
            process.returncode = code
            process.communicate.return_value = (output, b"password=secret")
            with (
                patch("orchestrator.core.scanner.shutil.which", return_value="/bin/semgrep"),
                patch(
                    "orchestrator.core.scanner.asyncio.create_subprocess_exec", return_value=process
                ),
            ):
                with self.assertRaises(ScanError) as caught:
                    await run_semgrep(self.root, "rules.yml")
                self.assertNotIn("secret", str(caught.exception))
        with patch("orchestrator.core.scanner.shutil.which", return_value=None):
            with self.assertRaises(ScanError):
                await run_semgrep(self.root, "rules.yml")

    def spec(self):
        return {
            "openapi": "3.0.3",
            "paths": {
                "/orders": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "state": {"type": "string", "enum": ["a", "b"]}
                                        },
                                    }
                                }
                            }
                        },
                        "responses": {
                            "200": {
                                "description": "OK",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {
                                                "state": {"type": "string", "enum": ["a"]}
                                            },
                                        }
                                    }
                                },
                            }
                        },
                    }
                }
            },
        }

    async def diff(self, old, new):
        self.write("before/orders/openapi.json", json.dumps(old))
        self.write("after/orders/openapi.json", json.dumps(new))
        return await OpenApiDiffValidator(str(self.root / "before")).validate(
            str(self.root / "after")
        )

    async def test_enum_variance_and_required_request(self):
        old = self.spec()
        new = copy.deepcopy(old)
        operation = new["paths"]["/orders"]["post"]
        request = operation["requestBody"]["content"]["application/json"]["schema"]
        request["properties"]["state"]["enum"] = ["a"]
        request["required"] = ["state"]
        operation["responses"]["200"]["content"]["application/json"]["schema"]["properties"][
            "state"
        ]["enum"] = ["a", "b"]
        result = await self.diff(old, new)
        self.assertEqual(result.violations_count, 3)
        self.assertTrue(all(v.severity == "ERROR" for v in result.violations))

    async def test_description_and_inline_reference_are_compatible(self):
        old = self.spec()
        new = copy.deepcopy(old)
        schema = new["paths"]["/orders"]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ]
        new["components"] = {"schemas": {"Order": schema}}
        new["paths"]["/orders"]["post"]["requestBody"]["content"]["application/json"]["schema"] = {
            "$ref": "#/components/schemas/Order"
        }
        new["paths"]["/orders"]["post"]["responses"]["200"]["description"] = "new prose"
        self.assertEqual((await self.diff(old, new)).violations_count, 0)

    async def test_missing_spec_and_skipped_baseline(self):
        old = self.spec()
        self.write("before/orders/openapi.yaml", __import__("yaml").safe_dump(old))
        (self.root / "after").mkdir()
        result = await OpenApiDiffValidator(str(self.root / "before")).validate(
            str(self.root / "after")
        )
        self.assertEqual(result.violations_count, 1)
        self.assertEqual(
            (await OpenApiDiffValidator().validate(str(self.root / "after"))).status,
            AnalysisStatus.SKIPPED,
        )
        with self.assertRaises(ValueError):
            await OpenApiDiffValidator(generate_specs=True).validate(str(self.root / "after"))

    async def test_graph_shared_cache_placeholders_and_no_external_nodes(self):
        self.write(
            "orders/src/main/resources/application.properties",
            "payments.url=http://payments:8080\n",
        )
        self.write(
            "payments/src/main/resources/application.properties",
            "spring.application.name=payments\n",
        )
        file = self.write("orders/src/main/java/Client.java", "")
        findings = SemgrepScan(
            tuple(
                [
                    SemgrepFinding(
                        path=Path(str(file)),
                        line=1,
                        message="TARGET=${payments.url}",
                        severity=Severity.ERROR,
                        check_id="fixture",
                    ),
                    SemgrepFinding(
                        path=Path(str(file)),
                        line=2,
                        message="TARGET=https://api.stripe.com",
                        severity=Severity.ERROR,
                        check_id="fixture",
                    ),
                ]
            )
        )
        with patch(
            "orchestrator.logical_analysis.graph_analysis.base_graph.run_semgrep",
            new=AsyncMock(return_value=findings),
        ) as scan:
            graphs = await asyncio.gather(
                *(GraphAnalysisValidator.get_graph(str(self.root)) for _ in range(3))
            )
            self.assertEqual(scan.await_count, 1)
            self.assertEqual(set(graphs[0].edges), {("orders", "payments")})
            self.assertEqual(len(graphs[0].graph["unresolved_calls"]), 1)

    async def test_global_version_is_service_scoped(self):
        self.write(
            "a/src/main/resources/application.yml",
            "server:\n  servlet:\n    context-path: /api/v1\n",
        )
        files = [self.write(f"{name}/src/main/java/C.java", "") for name in ("a", "b")]
        findings = SemgrepScan(
            tuple(
                [
                    SemgrepFinding(
                        path=Path(str(file)),
                        line=1,
                        message="unversioned",
                        severity=Severity.ERROR,
                        check_id="fixture",
                    )
                    for file in files
                ]
            )
        )
        with patch(
            "orchestrator.logical_analysis.contract_analysis.api_versioning.run_semgrep",
            new=AsyncMock(return_value=findings),
        ):
            result = await ApiVersioningValidator().validate(str(self.root))
        self.assertEqual(result.violations_count, 1)
        self.assertIn("/b/", result.violations[0].file)

    async def test_local_parent_inheritance_not_dependency_management(self):
        self.write(
            "pom.xml",
            "<project><groupId>x</groupId><artifactId>parent</artifactId><packaging>pom</packaging><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies><dependencyManagement><dependencies><dependency><artifactId>springdoc-openapi</artifactId></dependency></dependencies></dependencyManagement></project>",
        )
        self.write(
            "service/pom.xml",
            "<project><parent><groupId>x</groupId><artifactId>parent</artifactId></parent><artifactId>service</artifactId></project>",
        )
        result = await OpenApiSchemaValidator().validate(str(self.root))
        self.assertEqual(result.violations_count, 1)

    async def test_proto2_non_java(self):
        self.write(
            "python-service/orders.proto",
            'syntax = "proto2";\npackage orders;\n// no java required\n',
        )
        self.assertEqual((await GrpcSchemaValidator().validate(str(self.root))).violations_count, 0)

    async def test_self_cycle_and_configurable_chain(self):
        graph = nx.DiGraph([("a", "a"), ("a", "b"), ("b", "c"), ("c", "d")])
        with patch.object(GraphAnalysisValidator, "get_graph", new=AsyncMock(return_value=graph)):
            self.assertEqual(
                (await CyclicDependencyValidator().validate("unused")).violations_count, 1
            )
            self.assertEqual(
                (await MessageChainsValidator(4).validate("unused")).violations_count, 1
            )
            self.assertEqual(
                (await MessageChainsValidator(5).validate("unused")).violations_count, 0
            )

    def test_database_identity_and_credentials(self):
        normalize = SharedPersistencyValidator.normalize_database
        self.assertEqual(
            normalize("jdbc:postgresql://user:secret@DB:5432/orders"),
            normalize("postgres://db/orders"),
        )
        self.assertNotEqual(
            normalize("postgres://db:5433/orders"), normalize("postgres://db/orders")
        )
        self.assertNotEqual(normalize("mysql://db/orders"), normalize("postgres://db/orders"))
        self.assertNotIn("secret", normalize("mongodb://user:secret@db/orders"))
        self.assertIsNone(normalize("unknown://user:secret@db/orders"))


if __name__ == "__main__":
    unittest.main()
