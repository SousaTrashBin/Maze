"""Versioned direct-client evidence uses real JavaParser and upstream smell engines."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import extract_rest
from orchestrator.core.communication.resilience import extract_resilience
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/resilience"


class ResilienceTests(unittest.IsolatedAsyncioTestCase):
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
                java_facts = await extract_java(target, services, cache=cache)
                rest = extract_rest(target, services, java_facts, cache=cache)
                facts = extract_resilience(target, services, java_facts, rest, cache=cache)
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
                    _ingestion_cache = ExtractionCache(
                        target, load_context(target, target / "deployment.json")
                    )
                    facts = await extract_java(target, services, cache=_ingestion_cache)
                    rest = extract_rest(target, services, facts, cache=_ingestion_cache)
                    evidence = extract_resilience(
                        target, services, facts, rest, cache=_ingestion_cache
                    )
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
                _ingestion_cache = ExtractionCache(target, load_context(target, manifest))
                java_facts = await extract_java(target, services, cache=_ingestion_cache)
                facts = extract_resilience(
                    target,
                    services,
                    java_facts,
                    extract_rest(target, services, java_facts, cache=_ingestion_cache),
                    cache=_ingestion_cache,
                )
                with self.subTest(variant=variant):
                    state = (
                        facts[0].timeout
                        if variant in {"read-alias-conflict", "mp-read", "quoted-key"}
                        else facts[0].circuit_breaker
                    )
                    self.assertIs(state, expected)
