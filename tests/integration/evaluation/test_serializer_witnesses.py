"""Static extraction challenged by independently specified serializer cases.

The dynamic Java witness is run separately; these tests only run MAZE tooling.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import SchemaDirection
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.logical_analysis.contracts.wire_compatibility import compare_wire
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment


class SerializerWitnessExtractionTests(unittest.IsolatedAsyncioTestCase):
    def subject(self, root, code):
        source = root / "src/main/java/example"
        source.mkdir(parents=True)
        (root / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId>"
            "<dependencies><dependency><groupId>io.quarkus</groupId>"
            "<artifactId>quarkus-rest-client-jackson</artifactId><version>3.7.1</version>"
            "</dependency></dependencies></project>"
        )
        (source / "Payload.java").write_text("package example;\n" + code)

    async def test_ordinary_accessors_and_inferred_private_mutator_are_directional(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
class Ordinary {
 private String value;
 public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
class GetterOnly {
 private String value;
 public String getValue() { return value; }
}
class SetterOnly {
 private String value;
 public void setValue(String value) { this.value = value; }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            for name, serialize, deserialize in (
                ("Ordinary", True, True),
                ("GetterOnly", True, True),
                ("SetterOnly", False, True),
            ):
                with self.subTest(bean=name):
                    dto = next(d for d in facts.dtos if d.name == "example." + name)
                    if name == "SetterOnly":
                        self.assertTrue(any("empty-bean" in detail for detail in dto.limits))
                    else:
                        self.assertFalse(dto.limits)
                    self.assertIs(dto.serializer, SerializerKind.JACKSON)
                    self.assertEqual(len(dto.fields), 1)
                    field = dto.fields[0]
                    self.assertEqual(field.property_name, "value")
                    self.assertEqual((field.serialize, field.deserialize), (serialize, deserialize))
                    self.assertEqual(field.type, "java.lang.String")
                    self.assertTrue(field.jackson)

    async def test_private_field_annotations_merge_with_accessors_and_alias_is_input_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.annotation.JsonProperty;
class Renamed {
 @JsonProperty("display_name") @JsonAlias({"legacy", "old_name"}) private String value;
 public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
class ReadOnly {
 @JsonProperty(access=JsonProperty.Access.READ_ONLY) private String value;
 public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
class Ignored {
 private String value;
 @JsonIgnore public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            dtos = {d.name.rsplit(".", 1)[-1]: d for d in facts.dtos}
            self.assertFalse(dtos["Renamed"].limits)
            self.assertFalse(dtos["ReadOnly"].limits)
            self.assertTrue(any("empty-bean" in detail for detail in dtos["Ignored"].limits))
            renamed = dtos["Renamed"].fields[0]
            self.assertEqual(renamed.property_name, "display_name")
            self.assertEqual(renamed.aliases, ("legacy", "old_name"))
            self.assertTrue(renamed.serialize)
            self.assertTrue(renamed.deserialize)
            read_only = dtos["ReadOnly"].fields[0]
            self.assertEqual((read_only.serialize, read_only.deserialize), (True, False))
            ignored = dtos["Ignored"].fields[0]
            self.assertEqual((ignored.serialize, ignored.deserialize), (False, False))

    async def test_unresolved_accessor_conflicts_and_asymmetric_types_keep_gaps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
class Conflicting {
 private String value;
 public String getValue() { return value; }
 public void setValue(Integer value) { this.value = String.valueOf(value); }
 public void setValue(Boolean value) { this.value = String.valueOf(value); }
}
class Asymmetric {
 private String value;
 public String getValue() { return value; }
 public void setValue(Integer value) { this.value = String.valueOf(value); }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            self.assertTrue(facts.dtos)
            for dto in facts.dtos:
                self.assertTrue(dto.limits or any(f.limits for f in dto.fields))

    async def test_accessor_facts_survive_prepared_reload_and_relocation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            source = root / "source"
            self.subject(
                source,
                """public class Payload {
 @com.fasterxml.jackson.annotation.JsonAlias("legacy") private String value;
 public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
""",
            )
            prepared = await prepare(
                source, extraction_mode=ExtractionMode.NATIVE, generate_providers=False
            )
            dto = next(d for d in prepared.model.rest.dtos if d.name == "example.Payload")
            self.assertFalse(dto.limits)
            self.assertEqual([f.property_name for f in dto.fields], ["value"])
            self.assertEqual(dto.fields[0].aliases, ("legacy",))
            artifact = root / "prepared.json"
            prepared.save(artifact)
            relocated = root / "relocated"
            shutil.copytree(source, relocated)
            loaded = PreparedAnalysis.load(artifact, relocated)
            self.assertEqual(loaded.model.rest.dtos, prepared.model.rest.dtos)

    async def test_private_annotated_members_and_getter_collections_are_never_silently_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
import com.fasterxml.jackson.annotation.JsonGetter;
import com.fasterxml.jackson.annotation.JsonProperty;
class PrivateProperty {
 public String sibling;
 @JsonProperty("hidden") private String getHidden() { return "value"; }
}
class PrivateGetter {
 public String sibling;
 @JsonGetter("hidden") private String getHidden() { return "value"; }
}
class CustomPrivate {
 public String sibling;
 @com.fasterxml.jackson.databind.annotation.JsonSerialize(using=Unknown.class) private String hidden;
}
class GetterCollection {
 public String sibling;
 public java.util.List<String> getItems() { return new java.util.ArrayList<>(); }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            dtos = {d.name.rsplit(".", 1)[-1]: d for d in facts.dtos}
            for name in ("PrivateProperty", "PrivateGetter", "CustomPrivate"):
                with self.subTest(bean=name):
                    dto = dtos[name]
                    self.assertTrue(
                        dto.limits or any(f.property_name == "hidden" for f in dto.fields)
                    )
            collection = dtos["GetterCollection"]
            items = next(f for f in collection.fields if f.name == "items")
            self.assertTrue(collection.limits or items.limits)

    async def test_conflicting_property_names_access_and_custom_root_policy_abstain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonValue;
class Names {
 @JsonProperty("first") private String value;
 @JsonProperty("second") public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
class Access {
 @JsonProperty(access=JsonProperty.Access.READ_ONLY) private String value;
 @JsonProperty(access=JsonProperty.Access.WRITE_ONLY) public String getValue() { return value; }
 public void setValue(String value) { this.value = value; }
}
class CustomRoot {
 public int sibling;
 @JsonValue public String encoded() { return "value"; }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            self.assertTrue(facts.dtos)
            for dto in facts.dtos:
                with self.subTest(bean=dto.name):
                    self.assertTrue(dto.limits or any(f.limits for f in dto.fields))

    async def test_acronym_accessor_naming_cannot_fabricate_required_field_absence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """class Acronym {
 private String URL;
 public String getURL() { return URL; }
 public void setURL(String value) { URL = value; }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            call = RestOperation(
                ".",
                "provider",
                "Client.java",
                1,
                "POST",
                "/items",
                request_type="example.Acronym",
            )
            issues, gaps = compare_wire(
                call,
                facts.dtos,
                {"type": "object", "required": ["url"], "properties": {"url": {"type": "string"}}},
                {},
                SchemaDirection.REQUEST,
            )
            self.assertFalse(issues)
            self.assertTrue(any("naming" in gap.lower() for gap in gaps))
