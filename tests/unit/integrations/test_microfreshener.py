"""The research adapter rejects engine output unsupported by its owned input facts."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.services import Service
from orchestrator.core.integrations.microfreshener.adapter import analyze_microfreshener
from orchestrator.core.persistence.databases import DatabaseExtraction, DatabaseReference
from orchestrator.core.tooling.errors import ScanError


class MicroFreshenerBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_output_identity_selection_and_evidence_are_checked(self):
        references = DatabaseExtraction(
            (
                DatabaseReference("a", "postgres://data:5432/db", ()),
                DatabaseReference("b", "postgres://data:5432/db", ()),
            ),
            (),
        )
        for mutation in ("fingerprint", "detectors", "unsupported link", "empty cause"):

            async def output(*args, mutation=mutation, **kwargs):
                payload = json.loads(Path(args[2]).read_text())
                model = payload["model"]
                database = next(n["name"] for n in model["nodes"] if n["type"] == "datastore")
                links = [link for link in model["links"] if link["target"] == database]
                if mutation == "unsupported link":
                    links[0]["source"] = "unowned"
                elif mutation == "empty cause":
                    links = []
                response = dict(
                    schema_version=2,
                    evidence_fingerprint=payload["evidence_fingerprint"],
                    detectors=["shared-persistency"],
                    coverage=[],
                    results={
                        "groups": [],
                        "nodes": [
                            {
                                "name": database,
                                "type": "datastore",
                                "smells": [
                                    {
                                        "name": "Shared-persistency",
                                        "nodes": [],
                                        "links": links,
                                        "refactorings": [],
                                    }
                                ],
                            }
                        ],
                    },
                )
                if mutation == "fingerprint":
                    response["evidence_fingerprint"] = "0" * 64
                elif mutation == "detectors":
                    response["detectors"] = ["wobbly"]
                return json.dumps(response).encode()

            with (
                tempfile.TemporaryDirectory() as temporary,
                patch(
                    "orchestrator.core.integrations.microfreshener.adapter.TOOLS", Path(temporary)
                ),
                patch(
                    "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                    side_effect=output,
                ),
            ):
                with self.subTest(mutation=mutation), self.assertRaises(ScanError):
                    await analyze_microfreshener(
                        references, (Service("a", "a"), Service("b", "b")), (), "a" * 64
                    )

    async def test_cancelled_engine_is_not_converted_to_a_clean_result(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("orchestrator.core.integrations.microfreshener.adapter.TOOLS", Path(temporary)),
            patch(
                "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                side_effect=asyncio.CancelledError,
            ),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await analyze_microfreshener(DatabaseExtraction((), ()), (), (), "a" * 64)

    async def test_wobbly_findings_cannot_invent_operation_evidence(self):
        from orchestrator.core.communication.resilience import ClientResilience

        fact = ClientResilience(
            "a", "b", "a/Peer.java", 10, 20, 4, "sample.Peer", "get", "spring", True, False, (), ()
        )
        for mutation in ("protected", "foreign-id", "coverage"):

            async def output(*args, mutation=mutation, **kwargs):
                payload = json.loads(Path(args[2]).read_text())
                link = payload["model"]["links"][0]
                cause = {k: link[k] for k in ("source", "target", "type", "evidence_id")}
                if mutation == "foreign-id":
                    cause["evidence_id"] = "foreign"
                return json.dumps(
                    dict(
                        schema_version=2,
                        evidence_fingerprint=payload["evidence_fingerprint"],
                        detectors=["wobbly"],
                        coverage=[{"fabricated": True}] if mutation == "coverage" else [],
                        results=dict(
                            groups=[],
                            nodes=[
                                dict(
                                    name=link["source"],
                                    type="software",
                                    smells=[
                                        dict(
                                            name="Wobbly-service-interaction",
                                            nodes=[],
                                            links=[cause],
                                            refactorings=[],
                                        )
                                    ],
                                )
                            ],
                        ),
                    )
                ).encode()

            with (
                tempfile.TemporaryDirectory() as temporary,
                patch(
                    "orchestrator.core.integrations.microfreshener.adapter.TOOLS", Path(temporary)
                ),
                patch(
                    "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                    side_effect=output,
                ),
            ):
                with self.subTest(mutation=mutation), self.assertRaises(ScanError):
                    await analyze_microfreshener(
                        DatabaseExtraction((), ()),
                        (Service("a", "a"), Service("b", "b")),
                        (),
                        "a" * 64,
                        (fact,),
                        ("wobbly",),
                    )
