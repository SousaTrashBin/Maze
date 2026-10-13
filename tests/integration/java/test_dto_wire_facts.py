"""Real source extraction of bounded Jackson fields and serializer evidence."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java, verify_serializers
from orchestrator.core.java.serialization import SerializerKind, serializer_context


class DtoWireFactsTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_mapper_source_cannot_be_promoted_on_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "src/main/java/example"
            source.mkdir(parents=True)
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId>"
                "<dependencies><dependency><groupId>io.quarkus</groupId>"
                "<artifactId>quarkus-rest-client-jackson</artifactId></dependency></dependencies></project>"
            )
            payload = source / "Payload.java"
            payload.write_text(
                "package example; import com.fasterxml.jackson.databind.ObjectMapper; public class Payload { public int count; }"
            )
            services = discover_services(root)
            facts = await extract_java(root, services)
            self.assertIs(facts.dtos[0].serializer, SerializerKind.UNSUPPORTED)
            verify_serializers(root, facts.dtos, services)
            forged = replace(
                facts.dtos[0],
                serializer=SerializerKind.JACKSON,
                serializer_evidence=tuple(
                    e for e in facts.dtos[0].serializer_evidence if "Payload.java" not in e
                ),
            )
            with self.assertRaises(ValueError):
                verify_serializers(root, (forged,), services)
            payload.write_text('''package example;
// import com.fasterxml.jackson.databind.ObjectMapper;
public record Payload(String name) { static final String EXAMPLE = """
import com.fasterxml.jackson.databind.ObjectMapper;
@ClientObjectMapper
"""; }
''')
            self.assertIs(
                serializer_context(root, services[0], services)[0], SerializerKind.JACKSON
            )

    async def test_wire_names_access_and_nested_types_are_service_owned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "src/main/java/example"
            source.mkdir(parents=True)
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId>"
                "<dependencies><dependency><groupId>io.quarkus</groupId>"
                "<artifactId>quarkus-rest-client-jackson</artifactId><version>3.32.2</version>"
                "</dependency></dependencies></project>"
            )
            (source / "Payload.java").write_text("""package example;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonIgnore;
public class Payload {
 @JsonProperty(value="display_name", access=JsonProperty.Access.READ_ONLY) public String name;
 @JsonProperty(access=JsonProperty.Access.WRITE_ONLY) public String secret;
 @JsonIgnore(false) public String visible;
 @JsonIgnore public String hidden;
 public java.util.List<Item> items;
 public java.util.List<java.util.Map<String, String>> opaque;
 public Item[] array;
 public java.util.Set<Item> set;
 public Item child;
}
record Item(String name) {}
""")
            facts = await extract_java(root, discover_services(root))
            dto = next(d for d in facts.dtos if d.name == "example.Payload")
            self.assertFalse(dto.limits)
            self.assertEqual(dto.serializer, "jackson")
            self.assertTrue(dto.serializer_evidence)
            fields = {f.name: f for f in dto.fields}
            self.assertEqual(fields["name"].wire_name, "display_name")
            self.assertTrue(fields["name"].serialize)
            self.assertFalse(fields["name"].deserialize)
            self.assertFalse(fields["secret"].serialize)
            self.assertTrue(fields["secret"].deserialize)
            self.assertTrue(fields["visible"].serialize)
            self.assertFalse(fields["hidden"].serialize)
            self.assertEqual(fields["items"].shape.element.name, "example.Item")
            self.assertEqual(fields["opaque"].shape.kind, "array")
            self.assertEqual(fields["opaque"].shape.element.kind, "unknown")
            for name in ("array", "set"):
                self.assertEqual(fields[name].shape.kind, "array")
                self.assertEqual(fields[name].shape.element.name, "example.Item")
            item = next(d for d in facts.dtos if d.name == "example.Item")
            self.assertEqual([f.name for f in item.fields], ["name"])


if __name__ == "__main__":
    unittest.main()
