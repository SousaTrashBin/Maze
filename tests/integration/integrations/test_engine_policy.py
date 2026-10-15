"""Research topology uses independent engine edges without completing consumer contracts."""

import hashlib
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.communication.http import HttpDestinationWitness, RestOperation
from orchestrator.core.communication.topology import CallOrigin, architecture_calls
from orchestrator.core.integrations.code2dfd import ArchitectureOrigin, FlowKind
from orchestrator.core.java.models import HttpReceiverKind, JavaResponseKind
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import require_semgrep, tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/topology/spring-helper"
CALLER = "a/src/main/java/sample/Caller.java"


def subject(target: Path, body: str, *, lookalike: bool = False) -> None:
    shutil.copytree(CORPUS, target)
    (target / CALLER).write_text(
        "package sample;\n"
        + ("" if lookalike else "import org.springframework.web.client.RestTemplate;\n")
        + "public class Caller {\n"
        + " RestTemplate restTemplate;\n"
        + f" public String fetch() {{ {body} }}\n"
        + "}\n"
        + (
            'class RestTemplate { String getForObject(String url, Class<String> type) { return "local"; } }\n'
            if lookalike
            else ""
        )
    )


class EnginePolicyIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_forged_receiver_rows_cannot_admit_lookalike_or_ambiguous_source_sites(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            for lookalike in (True, False):
                with self.subTest(lookalike=lookalike):
                    target = base / str(lookalike)
                    call_body = (
                        'restTemplate.getForObject("http://b" + "/api/items", String.class);'
                    )
                    subject(
                        target,
                        "return " + call_body if lookalike else call_body + " return " + call_body,
                        lookalike=lookalike,
                    )
                    prepared = await prepare(target)
                    facts = prepared.model.architecture
                    java = prepared.cache.java
                    assert facts is not None and java is not None
                    source_call = next(c for c in java.http_calls if c.file == CALLER)
                    if lookalike:
                        self.assertIs(source_call.receiver, HttpReceiverKind.OTHER)
                    self.assertFalse(
                        any(w.file == CALLER for w in prepared.model.rest.destination_witnesses)
                    )
                    self.assertFalse(
                        any(c.source == "a" and c.destination == "b" for c in prepared.model.calls)
                    )
                    forged_operation = RestOperation(
                        "a",
                        None,
                        CALLER,
                        source_call.line,
                        "GET",
                        None,
                        response_kind=JavaResponseKind.CALL,
                        call_name=source_call.name,
                        column=source_call.column,
                        receiver=HttpReceiverKind.SUPPORTED,
                    )
                    forged_witness = HttpDestinationWitness(
                        "a",
                        "b",
                        CALLER,
                        source_call.line,
                        source_call.column,
                        source_call.name,
                        hashlib.sha256(b"http://b/api/items").hexdigest(),
                    )
                    rest = replace(
                        prepared.model.rest,
                        operations=(*prepared.model.rest.operations, forged_operation),
                        destination_witnesses=(forged_witness,),
                    )
                    calls = tuple(
                        dict.fromkeys(
                            (
                                *prepared.model.calls,
                                *architecture_calls(facts, prepared.services, rest),
                            )
                        )
                    )
                    self.assertTrue(any(c.source == "a" and c.destination == "b" for c in calls))
                    forged = replace(
                        prepared, model=replace(prepared.model, rest=rest, calls=calls)
                    )
                    with self.assertRaisesRegex(
                        ValueError, "source HTTP receiver|ambiguous same-line"
                    ):
                        forged.verify()
                    bundle = base / f"forged-{lookalike}.json"
                    forged.save(bundle)
                    with self.assertRaisesRegex(
                        ValueError, "source HTTP receiver|ambiguous same-line"
                    ):
                        PreparedAnalysis.load(bundle, target)

    async def test_independent_destination_recovery_preserves_contract_gap_and_portable_evidence(
        self,
    ):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            for selected in (False, True):
                with self.subTest(selected=selected):
                    target = base / str(selected)
                    subject(
                        target,
                        'return restTemplate.getForObject("http://b" + "/api/items", String.class);',
                    )
                    before = fingerprint(target)
                    research = await prepare(
                        target, deployment_manifest=target / "context.json" if selected else None
                    )
                    self.assertIs(research.cache.extraction_mode, ExtractionMode.RESEARCH)
                    facts = research.model.architecture
                    assert facts is not None
                    independent = [
                        flow
                        for flow in facts.flows
                        if flow.source == "a"
                        and flow.destination == "b"
                        and flow.kind is FlowKind.HTTP
                    ]
                    self.assertTrue(independent)
                    self.assertTrue(
                        all(f.origin is ArchitectureOrigin.UPSTREAM for f in independent)
                    )
                    calls = [
                        c for c in research.model.calls if c.source == "a" and c.destination == "b"
                    ]
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0].check_id, "code2dfd.http")
                    self.assertIs(calls[0].origin, CallOrigin.CODE2DFD)
                    self.assertFalse(
                        any(c.source == c.destination == "a" for c in research.model.calls)
                    )
                    operation = next(o for o in research.model.rest.operations if o.file == CALLER)
                    self.assertIsNone(operation.destination)
                    self.assertIsNone(operation.path)
                    witness = next(
                        w for w in research.model.rest.destination_witnesses if w.file == CALLER
                    )
                    self.assertEqual((witness.source, witness.destination), ("a", "b"))

                    native = await prepare(
                        target,
                        extraction_mode=ExtractionMode.NATIVE,
                        deployment_manifest=target / "context.json" if selected else None,
                    )
                    self.assertIsNone(native.model.architecture)
                    self.assertFalse(
                        any(c.source == "a" and c.destination == "b" for c in native.model.calls)
                    )
                    self.assertEqual(fingerprint(target), before)

                    bundle = base / f"prepared-{selected}"
                    research.save(bundle)
                    shutil.copytree(target, base / f"relocated-{selected}")
                    loaded = PreparedAnalysis.load(bundle, base / f"relocated-{selected}")
                    self.assertEqual(loaded.model.calls, research.model.calls)
                    self.assertEqual(
                        loaded.model.rest.destination_witnesses,
                        research.model.rest.destination_witnesses,
                    )
                    self.assertEqual(
                        loaded.preparation_fingerprint, research.preparation_fingerprint
                    )
                    damaged = replace(witness, argument_sha256="0" * 64)
                    rest = replace(
                        loaded.model.rest,
                        destination_witnesses=tuple(
                            damaged if w == witness else w
                            for w in loaded.model.rest.destination_witnesses
                        ),
                    )
                    with self.assertRaisesRegex(ValueError, "destination witness"):
                        replace(loaded, model=replace(loaded.model, rest=rest)).verify()
                    flow = independent[0]
                    location = replace(flow.locations[0], evidence_id="0" * 64)
                    architecture = replace(
                        facts,
                        flows=tuple(
                            replace(f, locations=(location, *f.locations[1:])) if f == flow else f
                            for f in facts.flows
                        ),
                    )
                    with self.assertRaises(ValueError):
                        replace(
                            loaded, model=replace(loaded.model, architecture=architecture)
                        ).verify()

    async def test_ambiguous_sites_receivers_and_external_hosts_do_not_admit_engine_edges(self):
        require_semgrep()
        cases = (
            (
                "same-line",
                'restTemplate.getForObject("http://b" + "/api/items", String.class); '
                'return restTemplate.getForObject("http://c" + "/api/items", String.class);',
                False,
            ),
            (
                "receiver-lookalike",
                'return restTemplate.getForObject("http://b" + "/api/items", String.class);',
                True,
            ),
            (
                "external-host",
                'return restTemplate.getForObject("http://outside.example" + "/b/api/items", String.class);',
                False,
            ),
        )
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            for name, body, lookalike in cases:
                for selected in (False, True):
                    with self.subTest(name=name, selected=selected):
                        target = base / f"{name}-{selected}"
                        subject(target, body, lookalike=lookalike)
                        before = fingerprint(target)
                        prepared = await prepare(
                            target,
                            deployment_manifest=target / "context.json" if selected else None,
                        )
                        facts = prepared.model.architecture
                        assert facts is not None
                        self.assertTrue(
                            any(
                                f.source == "a" and f.destination == "b" and f.kind is FlowKind.HTTP
                                for f in facts.flows
                            )
                        )
                        self.assertFalse(
                            any(w.file == CALLER for w in prepared.model.rest.destination_witnesses)
                        )
                        self.assertFalse(
                            any(
                                c.source == "a" and c.destination is not None
                                for c in prepared.model.calls
                            )
                        )
                        self.assertTrue(any(c.file == CALLER for c in prepared.model.coverage))
                        self.assertEqual(fingerprint(target), before)
