"""Per-operation work profiles follow call multiplicity, dispatch and remote handlers."""

import unittest
from collections import Counter
from dataclasses import replace

from orchestrator.core.communication.http import RestExtraction, RestOperation
from orchestrator.core.communication.operation_flow import FlowFacts, OperationFlow
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import Service
from orchestrator.core.energy.profile import minus, operation_profiles, render, rises
from orchestrator.core.java.models import (
    JavaDataAccess,
    JavaEndpoint,
    JavaFacts,
    JavaLoopCall,
    JavaSourceMethod,
)
from orchestrator.core.results import Severity
from orchestrator.energy_analysis.analyzer import OperationDeltaValidator
from tests.support.models import application_model


def method(service, cls, name, line, end, *, calls=(), loops=(), statements=1, supertypes=()):
    return JavaSourceMethod(
        f"{service}/{cls}.java",
        line,
        f"{service}.{cls}",
        name,
        0,
        None,
        end,
        calls,
        supertypes,
        loops,
        statements,
    )


def endpoint(service, cls, line, path, verb="GET"):
    return JavaEndpoint(
        service, f"{service}/{cls}.java", line, (path,), False, False, methods=(verb,)
    )


def facts(*, work_calls=("a.Svc#work/0", "a.Svc#work/0"), extra_methods=(), extra_ops=()):
    methods = (
        method("a", "Controller", "run", 2, 10, calls=work_calls, statements=3),
        method("a", "Svc", "work", 12, 20, statements=2),
        method("b", "Controller", "items", 2, 6, statements=4),
        method("b", "Controller", "save", 8, 12, statements=1),
        *extra_methods,
    )
    operations = (
        RestOperation("a", "b", "a/Svc.java", 14, "GET", "/b/items"),
        RestOperation("a", "b", "a/Svc.java", 16, "POST", "/b/save", column=5),
        *extra_ops,
    )
    java = JavaFacts(
        source_methods=methods,
        loops=(JavaLoopCall("a", "a/Svc.java", 16, "exchange", 5),),
        data_access=(
            JavaDataAccess("a", "a/Svc.java", 15, 9, "repository", "a.Repo"),
            JavaDataAccess("b", "b/Controller.java", 3, 9, "panache", "b.Item"),
        ),
    )
    return FlowFacts(
        tuple(Service(n, n) for n in "abd"),
        java,
        RestExtraction(operations),
        (
            endpoint("a", "Controller", 2, "/a/run"),
            endpoint("b", "Controller", 2, "/b/items"),
            endpoint("b", "Controller", 8, "/b/save", "POST"),
        ),
    )


class OperationProfileTests(unittest.TestCase):
    def test_downstream_http_counts_model_attributes_with_request_multiplicity(self):
        prepare = replace(
            method("b", "Controller", "prepare", 15, 20, statements=2), model_attribute=True
        )
        flow = facts(extra_methods=(prepare,))
        java = replace(
            flow.java,
            data_access=(
                *flow.java.data_access,
                JavaDataAccess("b", "b/Controller.java", 16, 9, "repository", "b.Repo"),
            ),
        )
        profiles = operation_profiles(replace(flow, java=java))
        entry = profiles["b", "GET", "/b/items"].demand["b"]
        self.assertEqual(entry.work, Counter({0: 6}))
        self.assertEqual(entry.data_accesses, Counter({0: 2}))
        downstream = profiles["a", "GET", "/a/run"].demand["b"]
        self.assertEqual(downstream.work, Counter({0: 12, 1: 6}))
        self.assertEqual(downstream.data_accesses, Counter({0: 4, 1: 2}))

    def test_multiplicity_loops_and_remote_handlers_compose(self):
        profile = operation_profiles(facts())["a", "GET", "/a/run"]
        a, b = profile.demand["a"], profile.demand["b"]
        self.assertEqual(a.requests, {"GET /a/run": Counter({0: 1})})
        self.assertEqual(a.work, Counter({0: 3 + 2 * 2}))
        self.assertEqual(a.data_accesses, Counter({0: 2}))
        self.assertEqual(
            dict(b.requests), {"GET /b/items": Counter({0: 2}), "POST /b/save": Counter({1: 2})}
        )
        # Two GET handlers (4 statements each) plus 2n POST handlers (1 statement each).
        self.assertEqual(b.work, Counter({0: 8, 1: 2}))
        self.assertEqual(b.data_accesses, Counter({0: 2}))
        self.assertEqual(profile.coverage, ())

    def test_looped_in_service_calls_carry_the_iteration_factor(self):
        looped = facts(work_calls=("a.Svc#work/0",))
        looped = replace(
            looped,
            java=replace(
                looped.java,
                source_methods=(
                    replace(looped.java.source_methods[0], loop_calls=("a.Svc#work/0",)),
                    *looped.java.source_methods[1:],
                ),
            ),
        )
        b = operation_profiles(looped)["a", "GET", "/a/run"].demand["b"]
        self.assertEqual(b.requests["GET /b/items"], Counter({1: 1}))
        self.assertEqual(b.requests["POST /b/save"], Counter({2: 1}))

    def test_dispatch_skips_declarations_and_flags_several_implementations(self):
        api = method("a", "Api", "find", 30, 30, statements=0)
        impl = method("a", "Impl", "find", 32, 34, statements=5, supertypes=("a.Api",))
        single = facts(work_calls=("a.Api#find/0",), extra_methods=(api, impl))
        profile = operation_profiles(single)["a", "GET", "/a/run"]
        self.assertEqual(profile.demand["a"].work, Counter({0: 3 + 5}))
        self.assertEqual(profile.coverage, ())
        other = method("a", "Other", "find", 36, 38, statements=7, supertypes=("a.Api",))
        several = facts(work_calls=("a.Api#find/0",), extra_methods=(api, impl, other))
        profile = operation_profiles(several)["a", "GET", "/a/run"]
        self.assertEqual(profile.demand["a"].work, Counter({0: 3 + 5 + 7}))
        self.assertEqual([c.reason for c in profile.coverage], [CoverageReason.AMBIGUOUS_SERVICE])

    def test_recursion_is_cut_and_recorded(self):
        loop = method("a", "Svc", "again", 40, 44, calls=("a.Svc#again/0",), statements=2)
        profile = operation_profiles(facts(work_calls=("a.Svc#again/0",), extra_methods=(loop,)))[
            "a", "GET", "/a/run"
        ]
        self.assertEqual(profile.demand["a"].work, Counter({0: 3 + 2}))
        self.assertIn("recursion", profile.coverage[0].detail)

    def test_missing_facts_are_coverage_not_zero_work(self):
        operations = (
            RestOperation("a", "d", "a/Svc.java", 17, "GET", "/d/x"),
            RestOperation("a", None, "a/Svc.java", 18, "GET", "/unknown"),
        )
        profiles = operation_profiles(facts(extra_ops=operations))
        profile = profiles["a", "GET", "/a/run"]
        self.assertEqual(profile.demand["d"].requests["GET /d/x"], Counter({0: 2}))
        self.assertEqual(
            {c.reason for c in profile.coverage},
            {CoverageReason.UNSUPPORTED_SOURCE, CoverageReason.DYNAMIC_DESTINATION},
        )
        orphan = replace(facts(), provider_endpoints=(endpoint("b", "Missing", 50, "/b/orphan"),))
        self.assertIn(
            "handler", operation_profiles(orphan)["b", "GET", "/b/orphan"].coverage[0].detail
        )

    def test_polynomial_helpers(self):
        delta = minus(Counter({0: 2, 1: 1}), Counter({0: 3}))
        self.assertEqual(render(delta), "-1 +n")
        self.assertTrue(rises(delta))
        self.assertEqual(render(Counter({2: -2})), "-2n^2")
        self.assertFalse(rises(Counter({2: -2, 0: 5})))


class OperationDeltaTests(unittest.IsolatedAsyncioTestCase):
    async def test_deltas_name_rising_services_and_skip_without_baseline(self):
        baseline = facts(work_calls=("a.Svc#work/0",))
        candidate = facts()
        model = application_model(
            services=candidate.services,
            java=candidate.java,
            rest=candidate.rest,
            provider_endpoints=candidate.provider_endpoints,
            baseline_flow=baseline,
        )
        result = await OperationDeltaValidator().validate(model)
        found = {
            v.presentation.identity: v for v in result.violations if v.presentation is not None
        }
        self.assertEqual(set(found), {("a", "GET", "/a/run", "a"), ("a", "GET", "/a/run", "b")})
        self.assertEqual({v.severity for v in found.values()}, {Severity.WARNING})
        b = found["a", "GET", "/a/run", "b"].issue
        self.assertIn("requests GET /b/items +1", b)
        self.assertIn("requests POST /b/save +n", b)
        self.assertIn("data accesses +1", b)
        self.assertNotRegex(b, r"(?i)joule|\bJ\b|watt")
        self.assertEqual(result.coverage, ())
        self.assertIn(
            "1 services have no source endpoints and receive no profiled call: d.", result.notes
        )
        reverse = await OperationDeltaValidator().validate(
            replace(model, java=baseline.java, baseline_flow=candidate)
        )
        self.assertEqual({v.severity for v in reverse.violations}, {Severity.INFO})
        skipped = await OperationDeltaValidator().validate(replace(model, baseline_flow=None))
        self.assertIn("baseline", skipped.skipped_reason or "")


class RouteSpecificityTests(unittest.TestCase):
    def test_unknown_segments_prefer_variable_routes_and_literals_prefer_literal_routes(self):

        services = (Service("a", "a"), Service("b", "b"))
        routes = (
            endpoint("b", "Controller", 2, "/contacts/{id}"),
            endpoint("b", "Controller", 8, "/contacts/welcome"),
        )
        flow = OperationFlow(FlowFacts(services, JavaFacts(), RestExtraction(()), routes))

        def lines(path: str) -> list[int]:
            operation = RestOperation("a", "b", "a/Svc.java", 1, "GET", path)
            return [e.line for e in flow.matching_endpoints("b", operation)]

        # An unknown id is not assumed to equal "welcome"; a literal call picks the literal route.
        self.assertEqual(lines("/contacts/{maze_dynamic}"), [2])
        self.assertEqual(lines("/contacts/welcome"), [8])
        self.assertEqual(lines("/contacts/42"), [2])
        # Only literal routes match an unknown segment: all stay candidates, an honest ambiguity.
        literal = (
            endpoint("b", "Controller", 2, "/order/tickets"),
            endpoint("b", "Controller", 8, "/order/admin"),
        )
        flow = OperationFlow(FlowFacts(services, JavaFacts(), RestExtraction(()), literal))
        self.assertEqual(lines("/order/{maze_dynamic}"), [2, 8])
