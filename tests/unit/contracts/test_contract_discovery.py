"""Generated contracts retain service identity without filename collisions."""

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from orchestrator.core.application import ContractDocument
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageReason


class ContractDiscoveryTests(unittest.TestCase):
    def test_yaml_date_examples_remain_json_strings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pom.xml").write_text("<project><artifactId>example</artifactId></project>")
            (root / "openapi.yaml").write_text(
                "openapi: 3.0.3\npaths: {}\ncomponents:\n  examples:\n"
                "    date: {value: 2022-03-10}\n"
                "    timestamp: {value: 2022-03-10T16:15:50Z}\n"
                "    offset: {value: 2022-03-10T16:15:50+02:00}\n"
                "    quoted: {value: '2022-03-10'}\n"
                "    number: {value: 42}\n"
                "    boolean: {value: true}\n"
                "    absent: {value: null}\n"
            )
            schema = OpenApiSpecRepository().load(root)["."]
            expected = {
                "date": {"value": "2022-03-10"},
                "timestamp": {"value": "2022-03-10T16:15:50Z"},
                "offset": {"value": "2022-03-10T16:15:50+02:00"},
                "quoted": {"value": "2022-03-10"},
                "number": {"value": 42},
                "boolean": {"value": True},
                "absent": {"value": None},
            }
            self.assertEqual(schema["components"]["examples"], expected)
            self.assertEqual(ContractDocument.from_schema(".", schema).decode(), schema)
            self.assertNotIsInstance(yaml.safe_load("value: 2022-03-10")["value"], str)

    def test_swagger_2_is_a_scoped_gap_and_invalid_documents_still_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for service in ("consumer-service", "orders-service"):
                (root / service).mkdir()
                (root / service / "package.json").write_text("{}")
            swagger = {"swagger": "2.0", "paths": {"/consumers": {"post": {}}}}
            schema = {"openapi": "3.0.3", "paths": {"/orders": {"get": {}}}}
            (root / "consumer-service" / "consumer_service_swagger.json").write_text(
                json.dumps(swagger)
            )
            (root / "orders-service" / "openapi.json").write_text(json.dumps(schema))
            repository = OpenApiSpecRepository()
            self.assertEqual(repository.load(root), {"orders-service": schema})
            self.assertEqual(
                [(gap.reason, gap.file) for gap in repository.coverage],
                [(CoverageReason.UNSUPPORTED, "consumer-service/consumer_service_swagger.json")],
            )
            (root / "orders-service" / "openapi.json").write_text(
                json.dumps({"openapi": "4.0", "paths": {}})
            )
            with self.assertRaisesRegex(ValueError, "Only OpenAPI 3.x"):
                OpenApiSpecRepository().load(root)

    def test_generated_aliases_manifest_and_ambiguity_are_conservative(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for service in ("orders-service", "payments-service"):
                (root / service).mkdir()
                (root / service / "package.json").write_text("{}")
            generated = root / "docs" / "generated"
            generated.mkdir(parents=True)
            schema = {"openapi": "3.0.3", "paths": {"/orders": {"get": {}}}}
            (generated / "orders_service_openapi.json").write_text(json.dumps(schema))
            (generated / "orders_service_openapi.yaml").write_text(yaml.safe_dump(schema))
            (generated / "api_openapi.json").write_text(json.dumps(schema))
            repository = OpenApiSpecRepository()
            self.assertEqual(repository.load(root), {"orders-service": schema})
            self.assertEqual(len(repository.coverage), 1)
            self.assertEqual(repository.coverage[0].reason, CoverageReason.MISSING_CONTRACT)
            (root / "maze-contracts.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "contracts": {"payments-service": "docs/generated/api_openapi.json"},
                    }
                )
            )
            self.assertEqual(set(repository.load(root)), {"orders-service", "payments-service"})
            self.assertFalse(repository.coverage)
            (root / "maze-contracts.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "contracts": {"payments-service": "../outside.json"},
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "repository-relative"):
                repository.load(root)
            (root / "maze-contracts.json").unlink()
            other = root / "other" / "orders_service"
            other.mkdir(parents=True)
            (other / "package.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Ambiguous generated contract"):
                repository.load(root)
