"""Generated contracts retain service identity without filename collisions."""

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from orchestrator.core.contracts import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageReason


class ContractDiscoveryTests(unittest.TestCase):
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
