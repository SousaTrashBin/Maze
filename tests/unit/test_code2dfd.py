"""External architecture evidence must retain relationship meaning and ownership."""

import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.communication.http import HttpClientBinding, RestExtraction
from orchestrator.core.communication.topology import architecture_call_coverage, architecture_calls
from orchestrator.core.discovery.services import Service
from orchestrator.core.integrations.code2dfd import (
    FlowKind,
    parse_engine_output,
    verify_architecture,
)


class ArchitectureEvidenceTests(unittest.TestCase):
    def test_relationships_and_unresolved_calls_remain_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "consumer").mkdir()
            (root / "consumer/Client.java").write_text("class Client {}\n")
            (root / "compose.yaml").write_text("services: {}\n")
            services = (Service("consumer", "consumer"), Service("provider", "provider"))
            data = {
                "schema_version": 1,
                "engine": "code2dfd",
                "nodes": [
                    {
                        "name": name,
                        "root": name,
                        "stereotypes": ["internal"],
                        "file": None,
                        "line": None,
                    }
                    for name in ("consumer", "provider")
                ],
                "flows": [
                    {
                        "sender": "consumer",
                        "receiver": destination,
                        "stereotypes": labels,
                        "file": file,
                        "line": 1,
                    }
                    for destination, labels, file in (
                        ("provider", ["restful_http"], "consumer/Client.java"),
                        (None, ["restful_http"], "consumer/Client.java"),
                        ("provider", ["restful_http"], "compose.yaml"),
                        (
                            "provider",
                            ["restful_http", "message_producer_kafka"],
                            "consumer/Client.java",
                        ),
                        ("provider", ["jdbc"], "consumer/Client.java"),
                    )
                ],
                "coverage": [{"file": ".", "line": 0, "detail": "Bounded engine coverage."}],
            }
            facts = parse_engine_output(data, root, services, "source")
            self.assertEqual(
                [f.kind for f in facts.flows],
                [
                    FlowKind.HTTP,
                    FlowKind.HTTP,
                    FlowKind.DEPLOYMENT,
                    FlowKind.MESSAGE,
                    FlowKind.DATABASE,
                ],
            )
            rest = RestExtraction(
                (),
                clients=(
                    HttpClientBinding("consumer", "provider", "consumer/Client.java", 1),
                    HttpClientBinding("consumer", None, "consumer/Client.java", 1),
                ),
            )
            calls = architecture_calls(facts, services, rest)
            self.assertEqual(len(calls), 2)
            self.assertEqual({c.destination for c in calls}, {"provider", None})
            self.assertEqual(architecture_calls(facts, services, RestExtraction(())), ())
            self.assertTrue(architecture_call_coverage(facts, services, RestExtraction(())))
            verify_architecture(root, facts, services, "source")
            damaged = replace(facts, flows=(replace(facts.flows[0], destination="consumer"),))
            with self.assertRaises(ValueError):
                verify_architecture(root, damaged, services, "source")
            for file, line in (
                ("../Client.java", 1),
                ("consumer/Client.java", True),
                ("consumer/Client.java", 999),
            ):
                invalid = copy.deepcopy(data)
                invalid["flows"][0].update(file=file, line=line)
                with self.subTest(file=file, line=line), self.assertRaises(ValueError):
                    parse_engine_output(invalid, root, services, "source")
            invalid = copy.deepcopy(data)
            invalid["coverage"] = []
            with self.assertRaises(ValueError):
                parse_engine_output(invalid, root, services, "source")

    def test_empty_recovery_retains_unsupported_source_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            facts = parse_engine_output(
                {
                    "schema_version": 1,
                    "engine": "code2dfd",
                    "nodes": [],
                    "flows": [],
                    "coverage": [{"file": ".", "line": 0, "detail": "Bounded coverage."}],
                },
                root,
                (Service("app", "."),),
                "source",
            )
            self.assertTrue(any(c.reason.value == "UNSUPPORTED_SOURCE" for c in facts.coverage))
            self.assertEqual(
                architecture_calls(facts, (Service("app", "."),), RestExtraction(())), ()
            )
