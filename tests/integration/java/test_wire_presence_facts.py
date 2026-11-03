"""Real parser and portable artifacts retain directional Jackson presence policy."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.results import Severity
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model as prepare
from orchestrator.pipeline.models import Pillar
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class WirePresenceFactTests(unittest.IsolatedAsyncioTestCase):
    def subject(self, root, code):
        source = root / "src/main/java/example"
        source.mkdir(parents=True)
        (root / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>sample</artifactId><dependencies><dependency><groupId>io.quarkus</groupId><artifactId>quarkus-rest-client-jackson</artifactId><version>3.7.1</version></dependency></dependencies></project>"
        )
        (source / "Payload.java").write_text(
            "package example;\nimport com.fasterxml.jackson.annotation.JsonInclude;\nimport com.fasterxml.jackson.annotation.JsonIgnoreProperties;\nimport com.fasterxml.jackson.annotation.JsonProperty;\nimport com.fasterxml.jackson.annotation.JsonSetter;\nimport com.fasterxml.jackson.annotation.Nulls;\n"
            + code
        )

    async def test_annotations_distinguish_omission_null_rejection_and_creator_presence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                "\n@JsonInclude(JsonInclude.Include.NON_NULL)\nclass NonNull {\n public String omitted;\n @JsonInclude(JsonInclude.Include.ALWAYS) public String included;\n}\nclass NullFail {\n private String value;\n public String getValue() { return value; }\n @JsonSetter(nulls=Nulls.FAIL) public void setValue(String value) { this.value=value; }\n}\nrecord Required(@JsonProperty(required=true) String value) {}\nclass OrdinaryRequired { @JsonProperty(required=true) public String value; }\n@JsonIgnoreProperties(ignoreUnknown=true)\nclass IgnoreExtras { public String value; }\n",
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
                "\n@JsonInclude(JsonInclude.Include.NON_EMPTY)\nclass NonEmpty { public String value; }\nclass UnknownNulls {\n public String sibling;\n @JsonSetter(nulls=Unknown.FAIL) public void setValue(String value) {}\n}\nclass Conflicting {\n @JsonSetter(nulls=Nulls.FAIL) private String value;\n public String getValue() { return value; }\n @JsonSetter(nulls=Nulls.SKIP) public void setValue(String value) { this.value=value; }\n}\nrecord VersionDependent(@JsonSetter(nulls=Nulls.FAIL) String value) {}\nrecord CustomCreator(String value) {\n @com.fasterxml.jackson.annotation.JsonCreator(mode=com.fasterxml.jackson.annotation.JsonCreator.Mode.DELEGATING)\n public CustomCreator(String value) { this.value=value; }\n}\nrecord CompactCreator(String value) {\n CompactCreator { if (value == null) throw new IllegalArgumentException(); }\n}\n",
            )
            facts = await extract_java(root, discover_services(root))
            self.assertTrue(facts.dtos)
            for dto in facts.dtos:
                with self.subTest(dto=dto.name):
                    self.assertTrue(dto.limits or any(field.limits for field in dto.fields))

    async def test_policy_facts_survive_source_removal_without_reextraction(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            source = root / "source"
            self.subject(
                source,
                "@JsonIgnoreProperties(ignoreUnknown=true)\npublic class Payload {\n @JsonInclude(JsonInclude.Include.NON_NULL) public String value;\n}\n",
            )
            prepared = await prepare(source)
            shutil.rmtree(source)
            with patch(
                "orchestrator.core.java.extraction.run_tool",
                side_effect=AssertionError("No source re-extraction"),
            ):
                report = await analyze(prepared, Pillar.LOGICAL, include_supporting_checks=True)
            self.assertIsNotNone(report.analysis)
            dto = prepared.rest.dtos[0]
            self.assertTrue(dto.ignores_unknown)
            self.assertTrue(dto.fields[0].omit_null)
            self.assertFalse(report.analysis.error_count)

    async def test_real_rest_findings_preserve_potential_null_warning(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            self.subject(
                root,
                'class Payload { public String value; }\n@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://provider")\ninterface Client {\n @jakarta.ws.rs.POST @jakarta.ws.rs.Path("/items")\n @jakarta.ws.rs.Consumes("application/json")\n String send(Payload body);\n}\n',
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
            result = await RestCompatibilityValidator().validate(await captured_model(root))
            self.assertFalse(result.errors)
            self.assertEqual(len(result.warnings), 1, result.to_dict())
            self.assertIs(result.warnings[0].severity, Severity.WARNING)
            self.assertEqual(result.warnings[0].rule_id, "maze:rest-request-compatible")
