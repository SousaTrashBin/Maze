"""Isolated source application fixtures; no target compilation or execution."""

import json
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tests.support.paths import FIXTURES


@contextmanager
def microservices() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="maze-tests-") as directory:
        target = Path(directory).resolve() / "project"
        shutil.copytree(FIXTURES / "microservices", target)
        yield target


def autooas_subject(root):
    for name in ("consumer", "spring", "quarkus"):
        directory = root / name
        java = directory / "src/main/java/example"
        resources = directory / "src/main/resources"
        java.mkdir(parents=True)
        resources.mkdir(parents=True)
        (directory / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0">'
            f"<modelVersion>4.0.0</modelVersion><artifactId>{name}</artifactId>"
            "<dependencies><dependency>"
            f"<groupId>{'io.quarkus' if name == 'quarkus' else 'org.springframework.boot'}</groupId>"
            f"<artifactId>{'quarkus-rest-jackson' if name == 'quarkus' else 'spring-boot-starter-web'}</artifactId>"
            "<version>3.4.0</version></dependency></dependencies></project>"
        )
        (resources / "application.properties").write_text(
            f"{'quarkus' if name == 'quarkus' else 'spring'}.application.name={name}\n"
            + (
                "quarkus.http.root-path=/edge\n"
                if name == "quarkus"
                else "server.servlet.context-path=/edge\n"
                if name == "spring"
                else ""
            )
        )
        (directory / "gradlew").write_text("#!/bin/sh\nexit 71\n")
        if name == "consumer":
            (java / "Client.java").write_text(
                "package example;\n"
                "import org.springframework.web.client.RestTemplate;\n"
                "class Client { void call(RestTemplate rest) {\n"
                'rest.getForObject("http://spring/edge/missing", String.class);\n'
                'rest.getForObject("http://quarkus/edge/v1/missing", String.class);\n'
                "} }\n"
            )
            continue
        (java / "Payload.java").write_text(
            "package example; import java.util.List;\n"
            "public class Payload {\n"
            'static { throwIfExecuted(); } static void throwIfExecuted() { throw new AssertionError("target executed"); }\n'
            "public String name; public List<Item> items; }\n"
        )
        (java / "Item.java").write_text(
            "package example; public class Item { public int count; }\n"
        )
        if name == "spring":
            source = (
                "package example; import org.springframework.web.bind.annotation.*;\n"
                '@RestController @RequestMapping("/items") public class Resource {\n'
                '@PostMapping(consumes="application/json", produces="application/json")\n'
                "public Payload create(@RequestBody Payload input) { return input; } }\n"
            )
        else:
            source = (
                "package example; import jakarta.ws.rs.*;\n"
                "import io.smallrye.mutiny.Uni;\n"
                "import org.jboss.resteasy.reactive.RestResponse;\n"
                '@Path("/items") @Produces("application/json") public class Resource {\n'
                "@GET public Uni<RestResponse<Payload>> get() { return null; } }\n"
            )
            (java / "RestApplication.java").write_text(
                "package example; import jakarta.ws.rs.ApplicationPath;\n"
                "import jakarta.ws.rs.core.Application;\n"
                '@ApplicationPath("/v1") public class RestApplication extends Application {}\n'
            )
        (java / "Resource.java").write_text(source)
    # Declared evidence is retained even when generated evidence is selected.
    (root / "spring/openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Declared", "version": "1"},
                "paths": {"/legacy": {"get": {"responses": {"200": {"description": "OK"}}}}},
            }
        )
    )
    manifest = root / "generation.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "services": {
                    name: {
                        "generator": "autooas",
                        "framework": name,
                        "sources": [f"{name}/src/main/java"],
                        "preparation": "Explicit source roots; no target build or application execution",
                        "context_path": "/edge",
                        "profile": "default",
                    }
                    for name in ("spring", "quarkus")
                },
            }
        )
    )
    return manifest


def code2dfd_subject(root):
    """Two source-only services with opposite declared MicroProfile client bindings."""
    for name, peer, framework in (
        ("consumer", "provider", "quarkus"),
        ("provider", "consumer", "spring"),
    ):
        directory = root / name
        java = directory / "src/main/java"
        resources = directory / "src/main/resources"
        java.mkdir(parents=True)
        resources.mkdir(parents=True)
        (directory / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0">'
            f"<modelVersion>4.0.0</modelVersion><artifactId>{name}</artifactId></project>"
        )
        (resources / "application.properties").write_text(
            f"{framework}.application.name={name}\n"
            f"quarkus.rest-client.peer.url=http://{peer}:8080\n"
        )
        if framework == "quarkus":
            source = (
                "package example;\n"
                "import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n"
                '@RegisterRestClient(configKey="peer")\n'
                "public interface Peer { String fetch(); }\n"
            )
        else:
            source = (
                "package example;\n"
                "import org.springframework.cloud.openfeign.FeignClient;\n"
                f'@FeignClient(name="{peer}")\n'
                "public interface Peer { String fetch(); }\n"
            )
        (java / "Peer.java").write_text(source)
    (root / "start.py").write_text("raise RuntimeError('Target application executed')\n")
