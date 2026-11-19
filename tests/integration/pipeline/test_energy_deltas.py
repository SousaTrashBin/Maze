"""The energy pillar reports exactly the per-request work a change adds, from captured source."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.results import Severity
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model

POM = (
    "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
    "<artifactId>{name}</artifactId><version>1</version><dependencies><dependency>"
    "<groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId>"
    "<version>3.4.0</version></dependency></dependencies></project>"
)


def application(root: Path, *, repeated: bool) -> Path:
    for name in ("orders", "stock"):
        (root / name / "src/main/java/example").mkdir(parents=True)
        (root / name / "src/main/resources").mkdir(parents=True)
        (root / name / "pom.xml").write_text(POM.format(name=name))
        (root / name / "src/main/resources/application.properties").write_text(
            f"spring.application.name={name}\n"
        )
    orders = root / "orders/src/main/java/example"
    (orders / "StockClient.java").write_text(
        "package example;\nimport org.springframework.web.client.RestTemplate;\n"
        "class StockClient {\n  private RestTemplate rest;\n"
        "  String stock() {\n"
        '    return rest.getForObject("http://stock/stock/items", String.class);\n  }\n}\n'
    )
    (orders / "OrderController.java").write_text(
        "package example;\nimport org.springframework.web.bind.annotation.*;\n"
        "@RestController\nclass OrderController {\n  private StockClient client;\n"
        '  @GetMapping("/orders")\n  String get() {\n'
        + ("    client.stock();\n" if repeated else "")
        + "    return client.stock();\n  }\n}\n"
    )
    stock = root / "stock/src/main/java/example"
    (stock / "ItemRepository.java").write_text(
        "package example;\nimport org.springframework.data.jpa.repository.JpaRepository;\n"
        "interface ItemRepository extends JpaRepository<Item, Long> {}\n"
    )
    (stock / "Item.java").write_text("package example;\nclass Item { Long id; }\n")
    (stock / "StockController.java").write_text(
        "package example;\nimport org.springframework.web.bind.annotation.*;\n"
        "@RestController\nclass StockController {\n  private ItemRepository repository;\n"
        '  @GetMapping("/stock/items")\n  String items() {\n'
        + ("    repository.findAll();\n" if repeated else "")
        + "    return String.valueOf(repository.count());\n  }\n}\n"
    )
    return root


class EnergyDeltaPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_remote_call_and_added_repository_call_are_the_only_deltas(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            baseline = application(root / "baseline", repeated=False)
            target = application(root / "candidate", repeated=True)
            model = await captured_model(target, baseline)
            report = await analyze(model, Pillar.ENERGY)
        assert report.analysis is not None
        (result,) = report.analysis.results
        self.assertEqual(result.coverage, ())
        self.assertIs(report.status, PillarStatus.PASSED)
        deltas = {
            v.presentation.identity: {e.label: e.value for e in v.presentation.entities[2:]}
            for v in result.violations
            if v.presentation is not None
        }
        self.assertEqual(
            deltas,
            {
                # The repeated call statement plus one more run of the one-statement client.
                ("orders", "GET", "/orders", "orders"): {"statements": "+2"},
                # One more stock request, each handler now making two data accesses.
                ("orders", "GET", "/orders", "stock"): {
                    "requests GET /stock/items": "+1",
                    "data accesses": "+3",
                    "statements": "+3",
                },
                ("stock", "GET", "/stock/items", "stock"): {
                    "data accesses": "+1",
                    "statements": "+1",
                },
            },
        )
        self.assertEqual({v.severity for v in result.violations}, {Severity.WARNING})
        self.assertIsNone(report.to_dict()["metrics"])
        logical = await analyze(model, Pillar.LOGICAL)
        security = await analyze(model, Pillar.SECURITY)
        decision = DecisionPolicy().evaluate((logical, security, report))
        self.assertNotIn("energy", " ".join(decision.reasons))
