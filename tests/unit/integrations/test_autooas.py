"""Reject provider outputs whose identity or completeness cannot be established."""

import copy
import unittest

from orchestrator.core.integrations.autooas import parse_output


class AutoOasBoundaryTests(unittest.TestCase):
    def test_wrong_profiles_missing_source_files_and_empty_coverage_are_rejected(self):
        payload = {
            "schema_version": 2,
            "engine": "autooas",
            "framework": "quarkus",
            "context_path": "/edge",
            "profile": "prod",
            "files": ["service/Resource.java"],
            "document": {"openapi": "3.0.3", "paths": {"/items": {"get": {}}}},
            "operations": [
                {
                    "path": "/items",
                    "method": "GET",
                    "file": "service/Resource.java",
                    "line": 1,
                    "declaring_type": "example.Resource",
                    "method_signature": "get()",
                }
            ],
            "coverage": ["Source-only heuristic coverage."],
        }
        output = parse_output(payload, ("service/Resource.java",), "quarkus", "/edge", "prod")
        self.assertTrue(output.coverage)
        for key, value in (
            ("schema_version", True),
            ("framework", "spring"),
            ("profile", "dev"),
            ("context_path", "/other"),
            ("files", []),
            ("coverage", []),
            ("operations", []),
            ("operations", [dict(payload["operations"][0], file="other/Resource.java")]),
            ("operations", [dict(payload["operations"][0], method="POST")]),
            ("operations", [dict(payload["operations"][0], line=True)]),
            ("document", {"openapi": "3.0.3", "paths": {}}),
        ):
            changed = copy.deepcopy(payload)
            changed[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse_output(changed, ("service/Resource.java",), "quarkus", "/edge", "prod")
