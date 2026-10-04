"""Exercise validators against real files and the actual Semgrep executable."""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

import yaml

from orchestrator.core.models import AnalysisStatus, Severity
from orchestrator.core.scanner import run_semgrep
from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from tests.support import BASELINE, microservices, require_semgrep, tool_environment


class ContractIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_yaml_refs_are_compatible_but_directional_contract_changes_fail(self) -> None:
        with microservices() as target:
            validator = OpenApiDiffValidator(BASELINE)
            compatible = await validator.validate(target)
            self.assertIs(compatible.status, AnalysisStatus.PASSED)
            self.assertEqual(compatible.violations_count, 0)
            path = target / "orders/src/main/resources/openapi.yaml"
            spec = yaml.safe_load(path.read_text())
            request = spec["components"]["schemas"]["Order"]
            request["properties"]["state"]["enum"] = ["pending"]
            request["required"] = ["state"]
            response = spec["paths"]["/api/v1/orders"]["post"]["responses"]["200"]["content"][
                "application/json"
            ]["schema"]
            response["properties"]["state"]["enum"] = ["pending", "paid"]
            path.write_text(yaml.safe_dump(spec))
            breaking = await validator.validate(target)
            self.assertIs(breaking.status, AnalysisStatus.FAILED)
            self.assertEqual(breaking.violations_count, 3)
            self.assertTrue(all(v.severity is Severity.ERROR for v in breaking.violations))
            self.assertEqual(
                {v.issue for v in breaking.violations},
                {
                    "Request enum accepts fewer values.",
                    "Required request fields added.",
                    "Response enum can produce values unknown to existing consumers.",
                },
            )


class GraphIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_scan_extracts_calls_excludes_tests_and_reuses_graph(self) -> None:
        require_semgrep()
        with (
            microservices() as target,
            patch.dict(os.environ, tool_environment()),
            patch(
                "orchestrator.logical_analysis.graph_analysis.base_graph.run_semgrep",
                new=AsyncMock(wraps=run_semgrep),
            ) as scan,
        ):
            graphs = await asyncio.gather(
                *(GraphAnalysisValidator.get_graph(target) for _ in range(3)),
                return_exceptions=True,
            )
            for graph in graphs:
                if isinstance(graph, BaseException):
                    raise graph
            self.assertEqual(scan.await_count, 1)  # Spy only: the real scanner still executes.
            self.assertTrue(all(graph is graphs[0] for graph in graphs))
            self.assertEqual(set(graphs[0].nodes), {"orders", "payments", "inventory"})
            self.assertEqual(
                set(graphs[0].edges), {("orders", "payments"), ("payments", "inventory")}
            )
            # External WebClient hosts do not become graph nodes.
            unresolved = graphs[0].graph["unresolved_calls"]
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(unresolved[0].file.name, "InventoryClient.java")
