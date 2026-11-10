"""External architecture evidence must retain relationship meaning and ownership."""

import copy
import hashlib
import json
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


def protocol_flow(row, locations=None):
    row = {**row, "origin": "upstream", "metadata_scope": "relationship"}
    witnesses = (
        locations
        if locations is not None
        else [{"file": row["file"], "line": row["line"], "span": None}]
    )

    witnesses = [{"scope": "call", **w} for w in witnesses]

    def digest(value):
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    identity = digest(
        [
            row["sender"],
            row["receiver"],
            sorted(row["stereotypes"]),
            row["origin"],
            row["metadata_scope"],
            witnesses,
        ]
    )
    return {
        **row,
        "relationship_id": identity,
        "locations": [{**w, "evidence_id": digest([identity, w])} for w in witnesses],
    }


class ArchitectureEvidenceTests(unittest.TestCase):
    def test_foreign_relationship_metadata_retains_qualified_call_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            services = tuple(
                Service(name, name) for name in ("consumer", "provider", "gateway", "prometheus")
            )
            for service in services:
                (root / service.root).mkdir()
            (root / "consumer/Client.java").write_text("class Client {}\n")
            for foreign in ("gateway/application.properties", "prometheus/Dockerfile"):
                (root / foreign).write_text("# Relationship metadata\n")
                locations = [
                    {"file": "consumer/Client.java", "line": 1, "span": None, "scope": "call"},
                    {"file": foreign, "line": 1, "span": None, "scope": "relationship"},
                ]
                row = {
                    "sender": "consumer",
                    "receiver": "provider",
                    "stereotypes": ["restful_http"],
                    "file": "consumer/Client.java",
                    "line": 1,
                }
                data = {
                    "schema_version": 3,
                    "engine": "code2dfd",
                    "nodes": [
                        {
                            "name": s.name,
                            "root": s.root,
                            "stereotypes": ["internal"],
                            "file": None,
                            "line": 0,
                        }
                        for s in services
                    ],
                    "flows": [protocol_flow(row, locations)],
                    "coverage": [{"file": ".", "line": 0, "detail": "Bounded."}],
                }
                with self.subTest(foreign=foreign):
                    facts = parse_engine_output(data, root, services, "source")
                    self.assertEqual(len(facts.flows[0].locations), 2)
                    rest = RestExtraction(
                        (),
                        clients=(
                            HttpClientBinding("consumer", "provider", "consumer/Client.java", 1),
                        ),
                    )
                    calls = architecture_calls(facts, services, rest)
                    self.assertEqual(
                        [(c.file.as_posix(), c.destination) for c in calls],
                        [("consumer/Client.java", "provider")],
                    )
                    self.assertEqual(architecture_calls(facts, services, RestExtraction(())), ())
                    verify_architecture(root, facts, services, "source")
                    forged = copy.deepcopy(locations)
                    forged[1]["scope"] = "call"
                    data["flows"] = [protocol_flow(row, forged)]
                    with self.assertRaises(ValueError):
                        parse_engine_output(data, root, services, "source")

    def test_relationship_locations_never_authorize_graph_calls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            services = (Service("consumer", "consumer"), Service("provider", "provider"))
            for service in services:
                (root / service.root).mkdir()
                (root / service.root / "Client.java").write_text("class Client {}\n")
            for file in ("consumer/Client.java", "provider/Client.java"):
                data = {
                    "schema_version": 3,
                    "engine": "code2dfd",
                    "nodes": [
                        {
                            "name": s.name,
                            "root": s.root,
                            "stereotypes": ["internal"],
                            "file": None,
                            "line": 0,
                        }
                        for s in services
                    ],
                    "flows": [
                        protocol_flow(
                            {
                                "sender": "consumer",
                                "receiver": "provider",
                                "stereotypes": ["restful_http"],
                                "file": file,
                                "line": 1,
                            },
                            [{"file": file, "line": 1, "span": None, "scope": "relationship"}],
                        )
                    ],
                    "coverage": [{"file": ".", "line": 0, "detail": "Bounded."}],
                }
                with self.subTest(file=file):
                    facts = parse_engine_output(data, root, services, "source")
                    rest = RestExtraction(
                        (), clients=(HttpClientBinding("consumer", "provider", file, 1),)
                    )
                    self.assertEqual(architecture_calls(facts, services, rest), ())
                    self.assertTrue(architecture_call_coverage(facts, services, rest))
                    verify_architecture(root, facts, services, "source")

    def test_relationships_and_unresolved_calls_remain_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "consumer").mkdir()
            (root / "consumer/Client.java").write_text("class Client {}\n")
            (root / "compose.yaml").write_text("services: {}\n")
            services = (Service("consumer", "consumer"), Service("provider", "provider"))
            data = {
                "schema_version": 3,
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
            data["flows"] = [protocol_flow(row) for row in data["flows"]]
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
                    "schema_version": 3,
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

    def test_all_owned_witnesses_are_checked_and_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "consumer").mkdir()
            for name in ("A", "B"):
                (root / f"consumer/{name}.java").write_text("class Client {}\n")
            (root / "provider").mkdir()
            (root / "provider/C.java").write_text("class Other {}\n")
            locations = [
                {"file": f"consumer/{name}.java", "line": 1, "span": [0, 5]} for name in ("A", "B")
            ]
            row = protocol_flow(
                {
                    "sender": "consumer",
                    "receiver": "provider",
                    "stereotypes": ["restful_http"],
                    "file": "consumer/A.java",
                    "line": 1,
                },
                locations,
            )
            data = {
                "schema_version": 3,
                "engine": "code2dfd",
                "nodes": [
                    {
                        "name": name,
                        "root": name,
                        "stereotypes": ["internal"],
                        "file": None,
                        "line": 0,
                    }
                    for name in ("consumer", "provider")
                ],
                "flows": [row],
                "coverage": [{"file": ".", "line": 0, "detail": "Bounded."}],
            }
            services = (Service("consumer", "consumer"), Service("provider", "provider"))
            facts = parse_engine_output(data, root, services, "source")
            self.assertEqual(len(facts.flows[0].locations), 2)
            rest = RestExtraction(
                (),
                clients=tuple(
                    HttpClientBinding("consumer", "provider", w["file"], 1) for w in locations
                ),
            )
            self.assertEqual(len(architecture_calls(facts, services, rest)), 2)
            verify_architecture(root, facts, services, "source")
            for mutation in (
                "duplicate",
                "id",
                "scope",
                "location_scope",
                "primary",
                "foreign",
                "span",
                "empty",
                "version",
            ):
                damaged = copy.deepcopy(data)
                flow = damaged["flows"][0]
                if mutation == "duplicate":
                    damaged["flows"].append(copy.deepcopy(flow))
                elif mutation == "id":
                    flow["locations"][1]["evidence_id"] = "0" * 64
                elif mutation == "scope":
                    flow["metadata_scope"] = "declaration"
                elif mutation == "location_scope":
                    flow["locations"][0]["scope"] = "relationship"
                elif mutation == "primary":
                    flow["file"] = "consumer/B.java"
                elif mutation == "foreign":
                    foreign = [{**w, "file": "provider/C.java"} for w in locations[:1]]
                    damaged["flows"][0] = protocol_flow(
                        {**flow, "file": "provider/C.java"}, foreign
                    )
                elif mutation == "span":
                    flow["locations"][0]["span"] = [True, 5]
                elif mutation == "empty":
                    flow["locations"] = []
                else:
                    damaged["schema_version"] = 1
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    parse_engine_output(damaged, root, services, "source")


class ArchitectureFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_raw_protocol_exception_is_not_published_as_scan_error(self):
        from unittest.mock import AsyncMock, patch

        from orchestrator.core.integrations.code2dfd import extract_code2dfd
        from orchestrator.core.tooling.errors import ScanError

        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch(
                    "orchestrator.core.integrations.code2dfd.run_tool",
                    new=AsyncMock(return_value=b"{}"),
                ),
                patch(
                    "orchestrator.core.integrations.code2dfd.parse_engine_output",
                    side_effect=KeyError("password=private-secret"),
                ),
            ):
                with self.assertRaises(ScanError) as raised:
                    await extract_code2dfd(Path(temporary), ())
        self.assertIn(
            "Code2DFD returned invalid or incomplete structural evidence", str(raised.exception)
        )
        self.assertNotIn("private-secret", str(raised.exception))
