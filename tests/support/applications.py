"""Isolated application fixtures; compilation prepares static inputs only."""

import json
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from orchestrator.core.tooling.toolchain import TOOLS, tool_command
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
            f"<modelVersion>4.0.0</modelVersion><artifactId>{name}</artifactId></project>"
        )
        (resources / "application.properties").write_text(
            f"{'quarkus' if name == 'quarkus' else 'spring'}.application.name={name}\n"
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


def compile_provider(target: Path, framework: str) -> Path:
    java = Path(tool_command("smallrye")[0])
    if framework == "spring":
        jar = "spring-web-6.2.11.jar"
        annotations = (
            "import org.springframework.web.bind.annotation.*; "
            '@RestController @RequestMapping("/actual")'
        )
        method = '@GetMapping(produces="application/json")'
    else:
        jar = "jakarta.ws.rs-api-3.1.0.jar"
        annotations = 'import jakarta.ws.rs.*; @Path("/actual")'
        method = '@GET @Produces("application/json")'
    source = target / "payments/src/main/java/Provider.java"
    # Loading this class would fail; indexing it must still produce a schema.
    source.write_text(
        annotations + " public class Provider { "
        'static { if (System.nanoTime() != 0) throw new AssertionError("target initialized"); } '
        + method
        + ' public Integer price() { throw new AssertionError("target invoked"); } }'
    )
    classes = target / "payments/target/classes"
    command = [
        str(java.with_name("javac")),
        "--release",
        "17",
        "-proc:none",
        "-cp",
        str(TOOLS / "lib" / jar),
        "-d",
        str(classes),
        str(source),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
    manifest = target / "maze-generation.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "services": {
                    "payments": {
                        "framework": framework,
                        "classes": ["payments/target/classes"],
                        "dependencies": [],
                        "context_path": "/",
                        "preparation": "javac --release 17 -proc:none Provider.java (isolated test fixture)",
                    }
                },
            }
        )
    )
    return manifest
