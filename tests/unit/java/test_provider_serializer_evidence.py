"""Portable scalar admission remains bound to real source selection."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import verify_serializers
from orchestrator.core.java.models import JavaEndpoint


class ProviderSerializerEvidenceTests(unittest.TestCase):
    def test_custom_mapper_cannot_admit_saved_scalar_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text("<project><artifactId>p</artifactId></project>")
            (root / "Mapper.java").write_text(
                "class Mapper { com.fasterxml.jackson.databind.ObjectMapper mapper; }"
            )
            services = discover_services(root)
            endpoint = JavaEndpoint(
                services[0].name,
                "Mapper.java",
                1,
                ("/items",),
                False,
                False,
                methods=("GET",),
                response_type="java.lang.String",
                response_media=("application/json",),
            )
            with self.assertRaisesRegex(ValueError, "serializer"):
                verify_serializers(root, (), services, endpoints=(endpoint,))
