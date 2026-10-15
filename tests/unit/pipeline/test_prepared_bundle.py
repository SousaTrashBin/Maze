"""Portable bundle import rejects damaged inventories before decoding facts."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.pipeline.artifacts.preparation import MODULES, SCHEMA_VERSION, read_bundle


class PreparedBundleTests(unittest.TestCase):
    def test_missing_unknown_redirected_and_damaged_modules_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            modules = {}
            for name, keys in MODULES.items():
                content = json.dumps({key: [] for key in keys}).encode()
                (root / (name + ".json")).write_bytes(content)
                modules[name] = {
                    "path": name + ".json",
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            manifest = {"schema_version": SCHEMA_VERSION, "modules": modules, "openapi": {}}
            (root / "manifest.json").write_text(json.dumps(manifest))
            self.assertIn("calls", read_bundle(root))
            for mutation in ("missing", "unknown", "redirected", "damaged", "legacy"):
                data = json.loads(json.dumps(manifest))
                if mutation == "missing":
                    del data["modules"]["topology"]
                elif mutation == "unknown":
                    data["modules"]["foreign"] = data["modules"]["topology"]
                elif mutation == "redirected":
                    data["modules"]["topology"]["path"] = "../topology.json"
                elif mutation == "damaged":
                    data["modules"]["topology"]["sha256"] = "0" * 64
                else:
                    data["schema_version"] = SCHEMA_VERSION - 1
                (root / "manifest.json").write_text(json.dumps(data))
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    read_bundle(root)
