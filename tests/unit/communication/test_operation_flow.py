"""A service path is a message chain only if one request can traverse every hop."""

import unittest
from pathlib import Path

from orchestrator.core.communication.http import RestExtraction, RestOperation
from orchestrator.core.communication.operation_flow import Flow, OperationFlow
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.models import JavaEndpoint, JavaFacts, JavaSourceMethod
from orchestrator.logical_analysis.graph.message_chains import MessageChainsValidator
from tests.support.models import application_model


def method(service, cls, name, line, end, calls=(), supertypes=(), count=0):
    return JavaSourceMethod(
        f"{service}/{cls}.java", line, f"{service}.{cls}", name, count, None, end, calls, supertypes
    )


def operation(source, destination, cls, line, verb, path):
    return RestOperation(source, destination, f"{source}/{cls}.java", line, verb, path)


def model(*, b_handler_calls_c: bool, c_path="/c/{id}"):
    services = tuple(Service(n, n) for n in "abc") + (Service("d", "d"),)
    ops = (
        operation("a", "b", "Client", 3, "GET", "/b/items"),
        operation("b", "c", "Impl", 12, "GET", "/c/42"),
        operation("c", "d", "Svc", 5, "POST", "/d"),
    )
    methods = (
        method("a", "Client", "call", 2, 4),
        # b: controller -> interface -> implementation helper that may call c.
        method("b", "Controller", "items", 2, 4, ("b.Api#list/0",)),
        method("b", "Controller", "other", 6, 8, ("b.Api#other/0",)),
        method(
            "b",
            "Impl",
            "list",
            10,
            14,
            ("b.Impl#fetch/0",) if b_handler_calls_c else (),
            ("b.Api",),
        ),
        method("b", "Impl", "fetch", 11, 13)
        if b_handler_calls_c
        else method("b", "Impl", "other", 11, 13, (), ("b.Api",)),
        method("c", "Controller", "get", 2, 4, ("c.Svc#run/0",)),
        method("c", "Svc", "run", 4, 6),
    )
    endpoints = (
        JavaEndpoint("b", "b/Controller.java", 1, ("/b/items",), False, False, methods=("GET",)),
        JavaEndpoint("c", "c/Controller.java", 1, (c_path,), False, False, methods=("GET",)),
    )
    calls = tuple(ServiceCall(o.source, o.destination, Path(o.file), o.line, "http") for o in ops)
    return application_model(
        services=services,
        calls=calls,
        rest=RestExtraction(ops),
        provider_endpoints=endpoints,
        java=JavaFacts(source_methods=methods),
    )


class OperationFlowTests(unittest.IsolatedAsyncioTestCase):
    def test_flow_requires_each_handler_to_reach_the_next_call(self):
        chain = ("a", "b", "c", "d")
        flowing = OperationFlow(model(b_handler_calls_c=True)).check(chain)
        self.assertIs(flowing.flow, Flow.FLOWS)
        self.assertIn("b.Controller.items", " ".join(flowing.witness))
        broken = OperationFlow(model(b_handler_calls_c=False)).check(chain)
        self.assertIs(broken.flow, Flow.NO_FLOW)

    def test_unmatched_handler_is_unknown_not_disproved(self):
        unmatched = OperationFlow(model(b_handler_calls_c=True, c_path="/elsewhere")).check(
            ("a", "b", "c", "d")
        )
        self.assertIs(unmatched.flow, Flow.UNKNOWN)
        self.assertIn("handler", unmatched.reason)

    async def test_validator_drops_disproved_chains_and_keeps_flowing_ones(self):
        validator = MessageChainsValidator(4)
        kept = await validator.validate(model(b_handler_calls_c=True))
        self.assertEqual([v.presentation.identity for v in kept.violations], [("a", "b", "c", "d")])
        dropped = await validator.validate(model(b_handler_calls_c=False))
        self.assertFalse(dropped.violations)
        self.assertTrue(any("not reported" in note for note in dropped.notes))
