"""Annotation observations must not claim missing input or element validation."""

import unittest

from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.java.models import JavaPayload
from orchestrator.core.results import AnalysisReport
from orchestrator.logical_analysis.contracts.json_validation import JsonSchemaValidator
from orchestrator.reporting.explanations import explain
from orchestrator.reporting.grouping import issue_groups
from tests.support.models import application_model


class ValidationAnnotationTests(unittest.IsolatedAsyncioTestCase):
    async def test_collection_and_object_guidance_preserves_raw_annotation_observation(self):
        for declared in ("List<String>", "java.util.ArrayList<java.lang.String>", "Item"):
            with self.subTest(declared=declared):
                payload = JavaPayload("api", "Api.java", 1, "body", declared, False, True)
                model = application_model(rest=RestExtraction((), payloads=(payload,)))
                result = await JsonSchemaValidator().validate(model)
                self.assertEqual(len(result.violations), 1)
                warning = result.violations[0]
                # Scalar collections keep element/size guidance as information, not a warning.
                self.assertEqual(len(result.warnings), int(declared == "Item"))
                self.assertEqual(
                    warning.issue,
                    "Complex JSON body parameter 'body' has no declared @Valid/@Validated annotation.",
                )
                self.assertIsNone(warning.presentation.identity)
                guidance = explain(issue_groups(AnalysisReport((result,)))[0])
                self.assertIn("manual", " ".join(result.notes))
                if declared != "Item":
                    self.assertIn("element", guidance.review)
                    self.assertIn("collection size", guidance.uncertainty)
                else:
                    self.assertIn("custom validation", guidance.review)
