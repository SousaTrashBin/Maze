"""Dependency selection must abstain when the default serializer is ambiguous."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.serialization import SerializerKind, serializer_context


class SerializationContextTests(unittest.TestCase):
    def test_default_dependencies_and_ambiguous_configuration(self):
        cases = (
            (("quarkus-rest-client-jackson",), "", "", SerializerKind.JACKSON),
            (("quarkus-rest-client-jsonb",), "", "", SerializerKind.OTHER),
            (("quarkus-rest-jackson", "quarkus-rest-jsonb"), "", "", SerializerKind.UNSUPPORTED),
            (
                ("quarkus-rest-jackson",),
                "<profiles><profile><id>prod</id></profile></profiles>",
                "",
                SerializerKind.UNSUPPORTED,
            ),
            (
                ("quarkus-rest-jackson",),
                "",
                "quarkus.jackson.fail-on-unknown-properties=true\n",
                SerializerKind.UNSUPPORTED,
            ),
            ((), "", "", SerializerKind.UNKNOWN),
        )
        for artifacts, extra, config, expected in cases:
            with (
                self.subTest(artifacts=artifacts, extra=extra, config=config),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                dependencies = "".join(
                    f"<dependency><groupId>io.quarkus</groupId><artifactId>{artifact}</artifactId><version>3.32.2</version></dependency>"
                    for artifact in artifacts
                )
                (root / "pom.xml").write_text(
                    f"<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId><dependencies>{dependencies}</dependencies>{extra}</project>"
                )
                if config:
                    resources = root / "src/main/resources"
                    resources.mkdir(parents=True)
                    (resources / "application.properties").write_text(config)
                services = discover_services(root)
                kind, evidence = serializer_context(root, services[0], services)
                self.assertIs(kind, expected)
                self.assertTrue(evidence)
