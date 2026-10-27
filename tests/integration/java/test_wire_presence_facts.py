"""Real parser and portable artifacts retain directional Jackson presence policy."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.results import Severity
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment


class WirePresenceFactTests(unittest.IsolatedAsyncioTestCase):
    def subject(self, root, code):
        source = root / "src/main/java/example"
        source.mkdir(parents=True)
        (root / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId>"
            "<dependencies><dependency><groupId>io.quarkus</groupId>"
            "<artifactId>quarkus-rest-client-jackson</artifactId><version>3.7.1</version>"
            "</dependency></dependencies></project>"
        )
        (source / "Payload.java").write_text(
            "package example;\n"
            "import com.fasterxml.jackson.annotation.JsonInclude;\n"
            "import com.fasterxml.jackson.annotation.JsonIgnoreProperties;\n"
            "import com.fasterxml.jackson.annotation.JsonProperty;\n"
            "import com.fasterxml.jackson.annotation.JsonSetter;\n"
            "import com.fasterxml.jackson.annotation.Nulls;\n" + code
        )

    async def test_annotations_distinguish_omission_null_rejection_and_creator_presence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
@JsonInclude(JsonInclude.Include.NON_NULL)
class NonNull {
 public String omitted;
 @JsonInclude(JsonInclude.Include.ALWAYS) public String included;
}
class NullFail {
 private String value;
 public String getValue() { return value; }
 @JsonSetter(nulls=Nulls.FAIL) public void setValue(String value) { this.value=value; }
}
record Required(@JsonProperty(required=true) String value) {}
class OrdinaryRequired { @JsonProperty(required=true) public String value; }
@JsonIgnoreProperties(ignoreUnknown=true)
class IgnoreExtras { public String value; }
""",
            )
            facts = await extract_java(root, discover_services(root))
            dtos = {dto.name.rsplit(".", 1)[-1]: dto for dto in facts.dtos}
            self.assertTrue(all(not dto.limits for dto in dtos.values()))
            inclusion = {field.name: field for field in dtos["NonNull"].fields}
            self.assertTrue(inclusion["omitted"].omit_null)
            self.assertFalse(inclusion["included"].omit_null)
            self.assertTrue(dtos["NullFail"].fields[0].rejects_null)
            self.assertFalse(dtos["NullFail"].fields[0].required_on_input)
            self.assertTrue(dtos["Required"].fields[0].required_on_input)
            self.assertFalse(dtos["Required"].fields[0].rejects_null)
            self.assertFalse(dtos["OrdinaryRequired"].fields[0].required_on_input)
            self.assertTrue(dtos["IgnoreExtras"].ignores_unknown)

    async def test_custom_or_conflicting_policies_remain_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                """
@JsonInclude(JsonInclude.Include.NON_EMPTY)
class NonEmpty { public String value; }
class UnknownNulls {
 public String sibling;
 @JsonSetter(nulls=Unknown.FAIL) public void setValue(String value) {}
}
class Conflicting {
 @JsonSetter(nulls=Nulls.FAIL) private String value;
 public String getValue() { return value; }
 @JsonSetter(nulls=Nulls.SKIP) public void setValue(String value) { this.value=value; }
}
record VersionDependent(@JsonSetter(nulls=Nulls.FAIL) String value) {}
record CustomCreator(String value) {
 @com.fasterxml.jackson.annotation.JsonCreator(mode=com.fasterxml.jackson.annotation.JsonCreator.Mode.DELEGATING)
 public CustomCreator(String value) { this.value=value; }
}
record CompactCreator(String value) {
 CompactCreator { if (value == null) throw new IllegalArgumentException(); }
}
""",
            )
            facts = await extract_java(root, discover_services(root))
            self.assertTrue(facts.dtos)
            for dto in facts.dtos:
                with self.subTest(dto=dto.name):
                    self.assertTrue(dto.limits or any(field.limits for field in dto.fields))

    async def test_policy_facts_relocate_and_import_rejects_missing_or_malformed_metadata(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            source = root / "source"
            self.subject(
                source,
                """@JsonIgnoreProperties(ignoreUnknown=true)
public class Payload {
 @JsonInclude(JsonInclude.Include.NON_NULL) public String value;
}
""",
            )
            prepared = await prepare(
                source, extraction_mode=ExtractionMode.NATIVE, generate_providers=False
            )
            artifact = root / "prepared.json"
            prepared.save(artifact)
            original = json.loads(artifact.read_text())
            self.assertEqual(original["schema_version"], 29)
            relocated = root / "relocated"
            shutil.copytree(source, relocated)
            loaded = PreparedAnalysis.load(artifact, relocated)
            self.assertEqual(loaded.model.rest.dtos, prepared.model.rest.dtos)
            dto = loaded.model.rest.dtos[0]
            self.assertTrue(dto.ignores_unknown)
            self.assertTrue(dto.fields[0].omit_null)
            for field in ("omit_null", "rejects_null", "required_on_input", "ignores_unknown"):
                for missing in (False, True):
                    with self.subTest(field=field, missing=missing):
                        data = json.loads(json.dumps(original))
                        row = data["java_dtos"][0]
                        if field != "ignores_unknown":
                            row = row["fields"][0]
                        if missing:
                            row.pop(field)
                        else:
                            row[field] = 1
                        artifact.write_text(json.dumps(data))
                        with self.assertRaises(ValueError):
                            PreparedAnalysis.load(artifact, relocated)
            artifact.write_text(json.dumps(original | {"schema_version": 28}))
            with self.assertRaises(ValueError):
                PreparedAnalysis.load(artifact, relocated)

    async def test_real_rest_findings_preserve_potential_null_warning(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            self.subject(
                root,
                """class Payload { public String value; }
@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://provider")
interface Client {
 @jakarta.ws.rs.POST @jakarta.ws.rs.Path("/items")
 @jakarta.ws.rs.Consumes("application/json")
 String send(Payload body);
}
""",
            )
            provider = root / "provider"
            provider.mkdir()
            (provider / "package.json").write_text('{"name":"provider"}')
            (provider / "openapi.json").write_text(
                json.dumps(
                    {
                        "openapi": "3.0.3",
                        "info": {"title": "Provider", "version": "1"},
                        "paths": {
                            "/items": {
                                "post": {
                                    "requestBody": {
                                        "content": {
                                            "application/json": {
                                                "schema": {
                                                    "type": "object",
                                                    "properties": {"value": {"type": "string"}},
                                                    "required": ["value"],
                                                }
                                            }
                                        }
                                    },
                                    "responses": {"200": {"description": "OK"}},
                                }
                            }
                        },
                    }
                )
            )
            result = await RestCompatibilityValidator().validate(root)
            self.assertFalse(result.errors)
            self.assertEqual(len(result.warnings), 1, result.to_dict())
            self.assertIs(result.warnings[0].severity, Severity.WARNING)
            self.assertEqual(result.warnings[0].rule_id, "maze:rest-request-compatible")
