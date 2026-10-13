"""Versioned direct-client evidence uses real JavaParser and upstream smell engines."""

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.communication.http import extract_rest
from orchestrator.core.communication.resilience import extract_resilience
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.pipeline.microfreshener import run_pilot
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/resilience"


class ResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_labels_with_real_engines(self):
        with patch.dict(os.environ, tool_environment()):
            data = await evaluate(CORPUS / "manifest.json")
        self.assertEqual(data["counts"]["true_positive"], 4)
        for key in (
            "false_positive",
            "false_negative",
            "incomplete_cases",
            "unexpected_coverage",
            "missing_coverage",
        ):
            self.assertEqual(data["counts"][key], 0, data["cases"])
        self.assertIsNone(data["precision"])
        self.assertIsNone(data["recall"])
        for case in data["cases"]:
            self.assertIsNotNone(case["preparation_seconds"])
            self.assertIsNone(case["native_comparator"])
            if case["id"].endswith("unknown"):
                self.assertIsNone(case["operation_evidence"][0]["timeout"])
            if case["id"].endswith("mixed"):
                self.assertEqual(len(case["operation_evidence"]), 2)
                ids = [f["evidence_id"] for f in case["operation_evidence"]]
                self.assertEqual(len(set(ids)), 2)
                self.assertEqual(len(case["actual_findings"]), 1)

    async def test_prepared_round_trip_separate_detectors_and_tampering(self):
        for framework in ("spring", "quarkus"):
            with (
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                target = root / "source"
                shutil.copytree(CORPUS / f"{framework}-mixed", target)
                manifest = target / "deployment.json"
                selected = json.loads(manifest.read_text())
                selected["services"][0]["environment"]["DATABASE_PASSWORD"] = "credentialSentinel"
                manifest.write_text(json.dumps(selected))
                before = fingerprint(target)
                prepared = await prepare(target, deployment_manifest=target / "deployment.json")
                prepared.save(root / "prepared")
                loaded = PreparedAnalysis.load(root / "prepared", target)
                self.assertEqual(loaded.model.resilience, prepared.model.resilience)
                self.assertNotIn("credentialSentinel", json.dumps(prepared.to_dict()))
                with patch(
                    "orchestrator.core.tooling.semgrep._scan", new_callable=AsyncMock
                ) as scanner:
                    self.assertEqual(await run_pilot(loaded, root / "pilot", ("wobbly",)), 0)
                    scanner.assert_not_awaited()
                report = json.loads((root / "pilot/microfreshener.json").read_text())
                self.assertNotIn("credentialSentinel", json.dumps(report))
                self.assertEqual(report["schema_version"], 2)
                self.assertEqual(report["selected_detectors"], ["wobbly"])
                self.assertEqual(len(report["results"][0]["violations"]), 1)
                self.assertIsNone(report["comparison"])
                self.assertIsNone(report["comparisons"]["wobbly"])
                self.assertFalse((root / "pilot/report.json").exists())
                self.assertEqual(fingerprint(target), before)
                fact = loaded.model.resilience[0]
                forged = replace(
                    loaded,
                    model=replace(
                        loaded.model, resilience=(replace(fact, column=fact.column + 1),)
                    ),
                )
                with self.assertRaisesRegex(ValueError, "resilience"):
                    forged.verify()
                module = root / "prepared/http.json"
                module.write_text(module.read_text() + " ")
                with self.assertRaises(ValueError):
                    PreparedAnalysis.load(root / "prepared", target)

    async def test_configuration_and_annotation_limits(self):
        variants = (
            ("profile", False),
            ("known-absent", True),
            ("unknown-override", None),
            ("cycle", None),
            ("alias-conflict", None),
            ("invalid", None),
            ("unsupported-version", None),
            ("inherited", None),
            ("shadow", None),
            ("customized", None),
        )
        for variant, expected in variants:
            with (
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                target = Path(temporary).resolve() / "source"
                shutil.copytree(CORPUS / "spring-unprotected", target)
                config = target / "consumer/src/main/resources/application.properties"
                manifest = target / "deployment.json"
                data = json.loads(manifest.read_text())
                environment = data["services"][0]["environment"]
                key = "spring.cloud.openfeign.client.config.peer.readTimeout"
                if variant == "profile":
                    config.write_text(config.read_text().replace(key + "=0", key + "=999"))
                    profile = config.with_name("application-prod.properties")
                    profile.write_text(key + "=0\n")
                    data["services"][0]["config_files"].append(
                        profile.relative_to(target).as_posix()
                    )
                elif variant == "known-absent":
                    config.write_text(config.read_text().replace(key + "=0", key + "=${WAIT:1000}"))
                    environment["WAIT"] = None
                elif variant == "unknown-override":
                    environment.pop("SPRING_CLOUD_OPENFEIGN_CLIENT_CONFIG_PEER_READTIMEOUT")
                elif variant == "cycle":
                    config.write_text(
                        config.read_text().replace(key + "=0", key + "=${A}\nA=${B}\nB=${A}")
                    )
                elif variant == "alias-conflict":
                    config.write_text(
                        config.read_text() + key.replace("readTimeout", "read-timeout") + "=999\n"
                    )
                elif variant == "invalid":
                    config.write_text(config.read_text().replace(key + "=0", key + "=-1"))
                elif variant == "unsupported-version":
                    pom = target / "consumer/pom.xml"
                    pom.write_text(pom.read_text().replace("4.3.0", "0.0.0"))
                else:
                    java = target / "consumer/src/main/java/sample/Peer.java"
                    text = java.read_text()
                    if variant == "customized":
                        text = text.replace(
                            'url="http://producer"',
                            'url="http://producer", configuration=Custom.class',
                        )
                    elif variant == "inherited":
                        text = text.replace("interface Peer {", "interface Peer extends Base {")
                    else:
                        text = (
                            text.replace(
                                "import org.springframework.cloud.openfeign.FeignClient;", ""
                            )
                            + "\n@interface FeignClient { String name(); String contextId(); String url(); }\n"
                        )
                    java.write_text(text)
                manifest.write_text(json.dumps(data))
                services = discover_services(target)
                cache = ExtractionCache(target, load_context(target, manifest))
                with extraction_scope(cache):
                    java_facts = await extract_java(target, services)
                    rest = extract_rest(target, services, java_facts)
                    facts = extract_resilience(target, services, java_facts, rest)
                with self.subTest(variant=variant):
                    if variant == "shadow":
                        self.assertEqual(facts, ())
                        self.assertEqual(rest.clients, ())
                        self.assertTrue(
                            any("not uniquely qualified" in c.detail for c in rest.coverage)
                        )
                    else:
                        self.assertEqual(len(facts), 1)
                        self.assertIs(facts[0].timeout, expected)
                        if expected is None:
                            self.assertTrue(facts[0].coverage)
                if variant == "customized":
                    self.assertTrue(java_facts.customizations)
                self.assertFalse(
                    any(
                        c.detail.startswith("Resilience customization:")
                        for c in java_facts.coverage
                    )
                )

    async def test_defaults_ambiguous_imports_and_non_response_timeouts(self):
        for framework in ("spring", "quarkus"):
            for variant in (
                "default",
                "connect-only",
                "overflow",
                "max-value",
                "ambiguous",
                "expression",
            ):
                with (
                    tempfile.TemporaryDirectory() as temporary,
                    patch.dict(os.environ, tool_environment()),
                ):
                    target = Path(temporary).resolve() / "source"
                    shutil.copytree(CORPUS / f"{framework}-unprotected", target)
                    config = target / "consumer/src/main/resources/application.properties"
                    java = target / "consumer/src/main/java/sample/Peer.java"
                    key = (
                        "spring.cloud.openfeign.client.config.peer.readTimeout"
                        if framework == "spring"
                        else "quarkus.rest-client.peer.read-timeout"
                    )
                    text = config.read_text()
                    expected = False
                    if variant == "default":
                        text = text.replace(key + "=0\n", "")
                        expected = True
                    elif variant == "overflow":
                        text = text.replace(
                            key + "=0", key + "=" + str(2**31 if framework == "spring" else 2**63)
                        )
                        expected = None
                    elif variant == "max-value":
                        text = text.replace(
                            key + "=0",
                            key + "=" + str(2**31 - 1 if framework == "spring" else 2**63 - 1),
                        )
                        expected = True
                    elif variant == "connect-only":
                        text += (
                            "spring.cloud.openfeign.client.config.peer.connectTimeout=10\nmanagement.health.timeout=10\n"
                            if framework == "spring"
                            else "quarkus.rest-client.peer.connect-timeout=10\nTimeout/value=10\n"
                        )
                        if framework == "quarkus":
                            java.write_text(
                                java.read_text().replace(
                                    " @GET",
                                    ' @org.eclipse.microprofile.faulttolerance.Retry(maxRetries=2)\n @org.eclipse.microprofile.faulttolerance.Fallback(fallbackMethod="fallback")\n @GET',
                                )
                            )
                    elif variant == "ambiguous":
                        imported = (
                            "org.springframework.cloud.openfeign.FeignClient"
                            if framework == "spring"
                            else "org.eclipse.microprofile.rest.client.inject.RegisterRestClient"
                        )
                        java.write_text(
                            java.read_text().replace(
                                "import " + imported + ";",
                                "import "
                                + imported.rsplit(".", 1)[0]
                                + ".*;\nimport example.other.*;",
                            )
                        )
                        expected = None
                    elif framework == "quarkus":
                        text = text.replace(
                            "quarkus.fault-tolerance.enabled=false",
                            "quarkus.fault-tolerance.enabled=true",
                        )
                        java.write_text(
                            java.read_text().replace(
                                " @GET", " @Timeout(value=computeTimeout())\n @GET"
                            )
                        )
                        expected = None
                    else:
                        text = text.replace(key + "=0", key + "=T(java.lang.Integer).MAX_VALUE")
                        expected = None
                    config.write_text(text)
                    services = discover_services(target)
                    with extraction_scope(
                        ExtractionCache(target, load_context(target, target / "deployment.json"))
                    ):
                        facts = await extract_java(target, services)
                        rest = extract_rest(target, services, facts)
                        evidence = extract_resilience(target, services, facts, rest)
                    with self.subTest(framework=framework, variant=variant):
                        if variant == "ambiguous":
                            self.assertEqual(evidence, ())
                            self.assertEqual(rest.clients, ())
                            self.assertTrue(
                                any("not uniquely qualified" in c.detail for c in rest.coverage)
                            )
                        else:
                            self.assertEqual(len(evidence), 1)
                            self.assertIs(evidence[0].timeout, expected)
                            if expected is None:
                                self.assertTrue(evidence[0].coverage)

    async def test_quarkus_enablement_scope_aliases_and_mp_settings(self):
        for variant, expected in (
            ("method-over-class", True),
            ("class-over-method", False),
            ("native-over-mp", False),
            ("unknown-enable", None),
            ("shadow-guard", None),
            ("read-alias-conflict", None),
            ("mp-read", True),
            ("quoted-key", True),
            ("conflicting-extension-version", None),
        ):
            with (
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                target = Path(temporary).resolve() / "source"
                shutil.copytree(CORPUS / "quarkus-breaker", target)
                config = target / "consumer/src/main/resources/application.properties"
                manifest = target / "deployment.json"
                data = json.loads(manifest.read_text())
                environment = data["services"][0]["environment"]
                java = target / "consumer/src/main/java/sample/Peer.java"
                text = config.read_text()
                if variant == "conflicting-extension-version":
                    pom = target / "consumer/pom.xml"
                    pom.write_text(
                        pom.read_text().replace(
                            "<artifactId>quarkus-rest-client-jackson</artifactId>",
                            "<artifactId>quarkus-rest-client-jackson</artifactId><version>4.0.0</version>",
                        )
                    )
                elif variant == "method-over-class":
                    text += "quarkus.fault-tolerance.sample.Peer.circuit-breaker.enabled=false\nquarkus.fault-tolerance.sample.Peer/get.circuit-breaker.enabled=true\n"
                elif variant == "class-over-method":
                    java.write_text(
                        java.read_text()
                        .replace(" @CircuitBreaker\n", "")
                        .replace(
                            '@RegisterRestClient(configKey="peer")',
                            '@CircuitBreaker\n@RegisterRestClient(configKey="peer")',
                        )
                    )
                    text += "quarkus.fault-tolerance.sample.Peer.circuit-breaker.enabled=false\nquarkus.fault-tolerance.sample.Peer/get.circuit-breaker.enabled=true\n"
                elif variant == "native-over-mp":
                    text += "quarkus.fault-tolerance.sample.Peer/get.circuit-breaker.enabled=false\nsample.Peer/get/CircuitBreaker/enabled=true\n"
                elif variant == "unknown-enable":
                    environment.pop("QUARKUS_FAULT_TOLERANCE_ENABLED")
                elif variant == "shadow-guard":
                    java.write_text(
                        java.read_text().replace(
                            "import org.eclipse.microprofile.faulttolerance.CircuitBreaker;", ""
                        )
                        + "\n@interface CircuitBreaker {}\n"
                    )
                elif variant == "read-alias-conflict":
                    text = (
                        text.replace("peer.read-timeout=0", "peer.read-timeout=1000")
                        + "quarkus.rest-client.sample.Peer.read-timeout=0\n"
                    )
                elif variant == "mp-read":
                    text = (
                        text.replace("quarkus.rest-client.peer.read-timeout=0\n", "")
                        + "peer/mp-rest/readTimeout=1000\n"
                    )
                else:
                    text = text.replace(
                        "quarkus.rest-client.peer.read-timeout=0",
                        'quarkus.rest-client."peer".read-timeout=1000',
                    )
                config.write_text(text)
                manifest.write_text(json.dumps(data))
                services = discover_services(target)
                with extraction_scope(ExtractionCache(target, load_context(target, manifest))):
                    java_facts = await extract_java(target, services)
                    facts = extract_resilience(
                        target, services, java_facts, extract_rest(target, services, java_facts)
                    )
                with self.subTest(variant=variant):
                    state = (
                        facts[0].timeout
                        if variant in {"read-alias-conflict", "mp-read", "quoted-key"}
                        else facts[0].circuit_breaker
                    )
                    self.assertIs(state, expected)
