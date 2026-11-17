"""Controller witness metadata is checked at the native helper boundary."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.protocol import _decode_structure
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.tooling.errors import ScanError


class ControllerWitnessTests(unittest.TestCase):
    def test_missing_malformed_or_duplicate_repository_witnesses_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "Controller.java").write_text("class Controller {}")
            service = Service("caller", ".")
            call = {"line": 3, "column": 20, "name": "save"}
            repository = {
                "name": "repository",
                "type": "example.ItemRepository",
                "line": 2,
                "calls": [call],
            }
            row = {
                "file": "Controller.java",
                "line": 1,
                "name": "Controller",
                "fields": ["ItemRepository"],
                "repositories": [repository],
            }

            def decode(value):
                return _decode_structure(
                    {"controllers": [value], "endpoints": [], "loops": [], "payloads": []},
                    root,
                    root,
                    service,
                    (service,),
                    SerializerKind.UNKNOWN,
                )[0]

            self.assertEqual(decode(row)[0].repositories[0].calls[0].column, 20)
            invalid = [
                {k: v for k, v in row.items() if k != "repositories"},
                row | {"repositories": None},
                row | {"repositories": [repository, repository]},
            ]
            for key in repository:
                invalid.append(
                    row | {"repositories": [{k: v for k, v in repository.items() if k != key}]}
                )
            for change in (
                {"type": "?ItemRepository"},
                {"line": True},
                {"calls": [call, call]},
                {"calls": [call | {"column": 0}]},
                {"calls": [call | {"name": ""}]},
                {"calls": [call | {"extra": True}]},
            ):
                invalid.append(row | {"repositories": [repository | change]})
            for value in invalid:
                with self.subTest(value=value), self.assertRaises(ScanError):
                    decode(value)
