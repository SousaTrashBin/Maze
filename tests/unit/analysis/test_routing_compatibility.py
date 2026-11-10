"""Model-only deployment compatibility never infers calls or listeners."""

import unittest
from dataclasses import replace

from orchestrator.core.application import ContractDocument
from orchestrator.core.communication.routing import RouteHop, RouteTrace
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.results import Severity
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from tests.support.models import application_model


class RoutingCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def model(self, **changes):
        trace = RouteTrace(
            "proxy/nginx.conf",
            1,
            "api",
            "/items",
            "GET",
            False,
            8080,
            8080,
            tuple(
                RouteHop(kind, kind, (SourceExcerpt(kind + ".txt", 1, kind),))
                for kind in ("nginx", "service", "workload", "listener")
            ),
            (),
        )
        document = ContractDocument.from_schema(
            "api",
            {
                "openapi": "3.0.3",
                "info": {"title": "api", "version": "1"},
                "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
            },
            ("api/openapi.yaml",),
        )
        return application_model(contracts=(document,), routing=(replace(trace, **changes),))

    async def test_complete_path_method_port_disagreements(self):
        for changes, rule in (
            ({}, None),
            ({"path": "/missing"}, RuleId.REST_ROUTE),
            ({"method": "POST"}, RuleId.REST_METHOD),
            ({"target_port": 9090}, RuleId.REST_PORT),
        ):
            with self.subTest(changes=changes):
                model = self.model(**changes)
                result = await RestCompatibilityValidator().validate(model)
                self.assertEqual(
                    [] if rule is None else [rule], [f.rule_id for f in result.violations]
                )
                if rule:
                    self.assertIs(result.violations[0].severity, Severity.ERROR)
                    self.assertEqual(4, len(result.violations[0].presentation.sources))
                self.assertFalse(model.edges)

    async def test_partial_path_warns_and_unknown_listener_only_reports_coverage(self):
        result = await RestCompatibilityValidator().validate(
            self.model(path="/missing", path_partial=True)
        )
        self.assertEqual([Severity.WARNING], [f.severity for f in result.violations])
        for changes in (
            {"limits": ("listener_unresolved",), "listener_port": None},
            {"limits": ("ownership_unresolved",)},
            {"limits": ("nginx_transformation_unsupported",)},
        ):
            result = await RestCompatibilityValidator().validate(self.model(**changes))
            self.assertFalse(result.violations)
            self.assertTrue(result.coverage)
        result = await RestCompatibilityValidator().validate(self.model(method=None))
        self.assertFalse(result.violations)
        self.assertTrue(any("method" in issue.detail for issue in result.coverage))
