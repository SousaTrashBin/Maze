"""Only two established absences produce a protection candidate."""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.communication.http import HttpClientBinding, RestExtraction, RestOperation
from orchestrator.core.communication.resilience import ClientResilience, ProtectionEvidence
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaClientMethod,
    JavaFacts,
    JavaHttpCall,
)
from orchestrator.logical_analysis.infrastructure.client_resilience import ClientResilienceValidator
from tests.support.models import application_model


class ClientResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tristate_and_witness_limits_are_model_only(self):
        fact = ClientResilience(
            "consumer",
            "provider",
            "consumer/Peer.java",
            2,
            1,
            1,
            "sample.Peer",
            "items",
            "spring",
            False,
            False,
            (ProtectionEvidence("build", "consumer/pom.xml", 0, "framework", "versioned"),),
            (),
        )
        for timeout, breaker, count in (
            (False, False, 1),
            (True, False, 0),
            (False, True, 0),
            (None, False, 0),
            (False, None, 0),
            (None, None, 0),
        ):
            with self.subTest(timeout=timeout, breaker=breaker):
                model = application_model(
                    resilience=(replace(fact, timeout=timeout, circuit_breaker=breaker),)
                )
                with patch.object(Path, "open", side_effect=AssertionError("filesystem access")):
                    result = await ClientResilienceValidator().validate(model)
                self.assertEqual(count, len(result.violations))
                if count:
                    self.assertEqual("WARNING", result.violations[0].severity.value)
                    self.assertTrue(any("versioned" in d for d in result.violations[0].details))
                if timeout is None or breaker is None:
                    self.assertTrue(result.coverage)
        result = await ClientResilienceValidator().validate(
            application_model(
                rest=RestExtraction(
                    (), clients=(HttpClientBinding("consumer", "provider", "Client.java", 1),)
                )
            )
        )
        self.assertTrue(any("unsupported" in c.detail.lower() for c in result.coverage))

    async def test_resttemplate_operation_without_client_binding_is_unknown(self):
        model = application_model(
            rest=RestExtraction(
                (RestOperation("consumer", "provider", "Client.java", 1, "GET", "/items"),)
            )
        )
        result = await ClientResilienceValidator().validate(model)
        self.assertFalse(result.violations)
        self.assertTrue(any("Unsupported direct HTTP" in c.detail for c in result.coverage))

    async def test_unsupported_operations_keep_positive_column_and_call_identity(self):
        for name in ("getForObject", "declaredClientMethod"):
            with self.subTest(name=name):
                operation = RestOperation(
                    "consumer",
                    "provider",
                    "Client.java",
                    7,
                    "GET",
                    "/items",
                    column=13,
                    call_name=name,
                )
                result = await ClientResilienceValidator().validate(
                    application_model(rest=RestExtraction((operation,)))
                )
                issue = next(c for c in result.coverage if "Unsupported direct HTTP" in c.detail)
                self.assertEqual(
                    ("Client.java", 7, 13, name),
                    (issue.file, issue.line, issue.column, issue.call_name),
                )
                self.assertEqual(name, issue.to_dict()["call_name"])
                self.assertFalse(result.violations)

        for java in (
            JavaFacts(
                http_calls=(
                    JavaHttpCall(
                        "Client.java", 7, 13, "getForObject", HttpReceiverKind.SUPPORTED, ()
                    ),
                )
            ),
            JavaFacts(
                client_methods=(
                    JavaClientMethod(
                        "Client.java", 7, 7, 13, "declaredClientMethod", (), "", "String"
                    ),
                )
            ),
        ):
            model = application_model(
                java=java,
                rest=RestExtraction(
                    (
                        RestOperation(
                            "consumer", "provider", "Client.java", 7, "GET", "/items", column=13
                        ),
                    )
                    if java.client_methods
                    else ()
                ),
            )
            result = await ClientResilienceValidator().validate(model)
            issue = next(c for c in result.coverage if "Unsupported direct HTTP" in c.detail)
            self.assertEqual(13, issue.column)
            self.assertEqual(
                "declaredClientMethod" if java.client_methods else "getForObject", issue.call_name
            )
