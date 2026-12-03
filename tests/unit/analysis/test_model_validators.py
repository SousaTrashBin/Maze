"""Every logical check consumes retained facts after source access ends."""

import hashlib
import json
import unittest
from contextlib import ExitStack
from dataclasses import FrozenInstanceError, replace
from io import StringIO
from pathlib import Path
from types import MappingProxyType
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.application import ContractDocument, MavenModule, ProtoDeclarationFact
from orchestrator.core.communication.http import RestExtraction, RestOperation
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.discovery.maven import MavenDependency
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaController,
    JavaEndpoint,
    JavaLoopCall,
    JavaPayload,
    JavaResponseKind,
)
from orchestrator.core.persistence.databases import DatabaseExtraction, DatabaseReference
from orchestrator.core.results import Severity, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.registry import build_validators
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.models import application_model


class ModelValidatorTests(unittest.IsolatedAsyncioTestCase):
    def model(self):
        source = "class Client {\n    void call() {}\n}\n"
        operation = RestOperation(
            "consumer",
            "provider",
            "consumer/Client.java",
            2,
            "GET",
            "/missing",
            response_kind=JavaResponseKind.CALL,
            receiver=HttpReceiverKind.SUPPORTED,
            call_name="getForObject",
        )
        endpoint = JavaEndpoint(
            "provider", "provider/Resource.java", 2, ("/items",), False, False, methods=("GET",)
        )
        return application_model(
            services=(Service("consumer", "consumer"), Service("provider", "provider")),
            source_files={"consumer/Client.java": source, "provider/Resource.java": source},
            calls=(
                ServiceCall("consumer", "provider", Path("consumer/Client.java"), 2, "test"),
                ServiceCall("provider", "consumer", Path("provider/Resource.java"), 2, "test"),
            ),
            rest=RestExtraction(
                (operation,),
                endpoints=(endpoint,),
                loops=(JavaLoopCall("consumer", "consumer/Client.java", 2, "getForObject", 0),),
                controllers=(
                    JavaController(
                        "provider", "provider/Resource.java", 2, "Resource", ("ItemRepository",)
                    ),
                ),
                payloads=(
                    JavaPayload(
                        "provider", "provider/Resource.java", 2, "item", "Item", False, True
                    ),
                ),
            ),
            contracts=(
                ContractDocument.from_schema(
                    "provider", {"openapi": "3.0.3", "paths": {"/items": {"get": {}}}}
                ),
            ),
            modules=(
                MavenModule(
                    "consumer/pom.xml",
                    "sample",
                    "consumer",
                    "jar",
                    (MavenDependency("sample", "shared"),),
                    (),
                ),
                MavenModule(
                    "provider/pom.xml",
                    "sample",
                    "provider",
                    "jar",
                    (
                        MavenDependency("sample", "shared"),
                        MavenDependency("org.springframework.boot", "spring-boot-starter-web"),
                    ),
                    (),
                ),
                MavenModule("shared/pom.xml", "sample", "shared", "jar", (), ()),
            ),
            databases=DatabaseExtraction(
                (
                    DatabaseReference("consumer", "postgres://db:5432/shared", ()),
                    DatabaseReference("provider", "postgres://db:5432/shared", ()),
                ),
                (),
            ),
            hardcoded_endpoints=(
                Violation(
                    severity=Severity.WARNING,
                    file="consumer/Client.java",
                    line_number=2,
                    line_content="localhost",
                    issue="Hardcoded endpoint",
                    rule_id=RuleId.HARDCODED_ENDPOINT,
                ),
            ),
            provider_endpoints=(endpoint,),
            proto_declarations=(
                ProtoDeclarationFact("provider/service.proto", False, False, False, True),
            ),
        )

    async def test_all_checks_work_without_any_source_filesystem_access(self):
        model = self.model()
        with ExitStack() as stack:
            for operation in ("open", "read_text", "read_bytes", "is_file", "is_dir", "rglob"):
                stack.enter_context(
                    patch.object(
                        Path, operation, side_effect=AssertionError("Source access after ingestion")
                    )
                )
            report = await run_validators(
                build_validators(chain_length=2, hub_degree=1),
                model,
            )
            for view in ReportView:
                terminal = StringIO()
                TextReporter(view=view).render(report, stream=terminal)
                self.assertTrue(terminal.getvalue())
                self.assertTrue(MarkdownReporter().render(report, view))
        self.assertEqual(len(report.results), 33)
        self.assertFalse([r.failure_reason for r in report.results if r.failure_reason])
        found = {r.check_id for r in report.results if r.violations}
        self.assertTrue(
            {
                LogicalCheckId.HARDCODED_ENDPOINTS,
                LogicalCheckId.SHARED_PERSISTENCY,
                LogicalCheckId.SHARED_LIBRARIES,
                LogicalCheckId.API_VERSIONING,
                LogicalCheckId.REST_COMPATIBILITY,
                LogicalCheckId.CYCLIC_DEPENDENCY,
                LogicalCheckId.MESSAGE_CHAINS,
                LogicalCheckId.HUBLIKE_DEPENDENCY,
                LogicalCheckId.CHATTY_CALLS,
                LogicalCheckId.PROTOBUF_DECLARATIONS,
                LogicalCheckId.JSON_VALIDATION,
                LogicalCheckId.CONTROLLER_LAYERING,
                LogicalCheckId.OPENAPI_TOOLING,
            }.issubset(found)
        )
        rest = next(r for r in report.results if r.check_id == LogicalCheckId.REST_COMPATIBILITY)
        self.assertEqual(rest.violations[0].file, "consumer/Client.java")
        self.assertTrue(rest.violations[0].presentation.sources)

    async def test_caller_owned_mappings_cannot_change_sibling_model_analysis(self):
        files = {
            "consumer/Client.java": "class Client {\n    void call() {}\n}\n",
            "provider/Resource.java": "class Resource {}",
        }
        hashes = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}
        provider = {"server.servlet.context-path": "/v1"}
        configuration = {"provider": provider}
        versions = {"javaparser": "locked"}
        model = replace(
            self.model(),
            source_files=MappingProxyType(files),
            source_hashes=MappingProxyType(hashes),
            configuration=MappingProxyType(configuration),
            tool_versions=MappingProxyType(versions),
        )
        sibling = replace(model, target_name="sibling")
        validators = build_validators(chain_length=2, hub_degree=1)
        expected = await run_validators(validators, model)
        original_files, original_hashes = dict(files), dict(hashes)
        files.clear()
        hashes.clear()
        provider["server.servlet.context-path"] = "/changed"
        configuration.clear()
        versions["javaparser"] = "changed"
        for captured in (model, sibling):
            self.assertEqual(captured.source_files, original_files)
            self.assertEqual(captured.source_hashes, original_hashes)
            self.assertEqual(
                captured.configuration, {"provider": {"server.servlet.context-path": "/v1"}}
            )
            self.assertEqual(captured.tool_versions, {"javaparser": "locked"})
            for mapping in (
                captured.source_files,
                captured.source_hashes,
                captured.configuration,
                captured.configuration["provider"],
                captured.tool_versions,
            ):
                with self.assertRaises(TypeError):
                    mapping["mutation"] = "changed"
            with ExitStack() as stack:
                for operation in ("open", "read_text", "read_bytes", "is_file", "is_dir", "rglob"):
                    stack.enter_context(
                        patch.object(
                            Path, operation, side_effect=AssertionError("Offline checks only")
                        )
                    )
                actual = await run_validators(validators, captured)
            self.assertEqual(actual, expected)
            self.assertEqual(len(actual.results), 33)

    async def test_graph_consumers_share_evidence_without_sharing_mutable_graphs(self):
        from orchestrator.core.communication.topology import call_graph
        from orchestrator.core.coverage import CoverageIssue, CoverageReason
        from orchestrator.evaluation.static.manifest import ExpectedDependency, ExpectedUnresolved
        from orchestrator.evaluation.static.topology import evaluate_topology

        model = self.model()
        unknown = ServiceCall("consumer", None, Path("consumer/Client.java"), 3, "dynamic")
        model = replace(
            model,
            services=(*model.services, Service("isolated", "isolated")),
            calls=(*model.calls, unknown),
            coverage=(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    "consumer/Client.java",
                    3,
                    "Unknown destination",
                ),
            ),
        )
        graphs = []

        def recorded(captured):
            graph = call_graph(captured)
            graphs.append(graph)
            return graph

        with ExitStack() as stack:
            builders = [
                stack.enter_context(patch(module + ".call_graph", side_effect=recorded))
                for module in (
                    "orchestrator.logical_analysis.graph.cyclic_dependency",
                    "orchestrator.logical_analysis.graph.message_chains",
                    "orchestrator.logical_analysis.graph.hublike_dependency",
                    "orchestrator.evaluation.static.topology",
                )
            ]
            for operation in (
                "open",
                "read_text",
                "read_bytes",
                "is_file",
                "is_dir",
                "exists",
                "rglob",
            ):
                stack.enter_context(
                    patch.object(
                        Path, operation, side_effect=AssertionError("Offline graph consumers only")
                    )
                )
            report = await run_validators(
                build_validators(chain_length=2, hub_degree=1),
                model,
            )
            cycle = next(
                r for r in report.results if r.check_id == LogicalCheckId.CYCLIC_DEPENDENCY
            )
            topology = evaluate_topology(model, None, cycle)
        self.assertEqual(len(report.results), 33)
        self.assertFalse([r.failure_reason for r in report.results if r.failure_reason])
        for builder in builders:
            builder.assert_called_once_with(model)
        self.assertEqual(len({id(graph) for graph in graphs}), 4)
        for graph in graphs:
            self.assertEqual(set(graph.nodes), {"consumer", "provider", "isolated"})
            self.assertEqual(set(graph.edges), set(model.edges))
            self.assertEqual(graph.graph["calls"], model.calls)
            self.assertEqual(graph.graph["unresolved_calls"], (unknown,))
        self.assertEqual(topology.edges, tuple(ExpectedDependency(*edge) for edge in model.edges))
        self.assertEqual(
            topology.unresolved, (ExpectedUnresolved("consumer", "consumer/Client.java", 3),)
        )
        self.assertEqual(
            [c.services for c in topology.cycles],
            [v.presentation.identity for v in cycle.violations],
        )
        self.assertEqual(topology.counts.unlabeled_cases, 1)
        self.assertTrue(topology.partial)
        graphs[0].clear()
        for graph in graphs[1:]:
            self.assertEqual(set(graph.edges), set(model.edges))
            self.assertEqual(graph.graph["calls"], model.calls)
        self.assertEqual(set(call_graph(model).edges), set(model.edges))

    async def test_security_placeholder_is_source_free_unavailable_and_identity_bound(self):
        from orchestrator.pipeline.analysis import _unavailable_report, analyze
        from orchestrator.pipeline.models import Pillar, PillarStatus

        model = replace(
            self.model(),
            source_fingerprint="captured",
            rule_fingerprint="rules",
            baseline_fingerprint="previous",
            source_revision="revision",
        )
        with ExitStack() as stack:
            for operation in (
                "open",
                "read_text",
                "read_bytes",
                "exists",
                "is_file",
                "is_dir",
                "rglob",
            ):
                stack.enter_context(
                    patch.object(
                        Path,
                        operation,
                        side_effect=AssertionError("Placeholder must not access files"),
                    )
                )
            runner = stack.enter_context(
                patch(
                    "orchestrator.pipeline.analysis.run_validators",
                    new=AsyncMock(
                        side_effect=AssertionError("Placeholder must not run validators")
                    ),
                )
            )
            tools = stack.enter_context(
                patch(
                    "orchestrator.core.tooling.toolchain.run_tool",
                    new=AsyncMock(side_effect=AssertionError("Placeholder must not run tools")),
                )
            )
            report = await analyze(model, Pillar.SECURITY)
            with self.assertRaisesRegex(ValueError, "Logical analysis has an implementation"):
                _unavailable_report(model, Pillar.LOGICAL)
        runner.assert_not_awaited()
        tools.assert_not_awaited()
        self.assertIs(report.pillar, Pillar.SECURITY)
        self.assertIs(report.status, PillarStatus.NOT_IMPLEMENTED)
        self.assertIsNone(report.analysis)
        self.assertFalse(report.coverage_complete)
        self.assertEqual(
            (
                report.source_fingerprint,
                report.rule_fingerprint,
                report.baseline_fingerprint,
                report.source_revision,
            ),
            ("captured", "rules", "previous", "revision"),
        )
        self.assertEqual(
            report.reason, "No static analyzer implemented; no score or estimate produced."
        )
        payload = report.to_dict()
        self.assertEqual(payload["results"], [])
        for field in ("errors", "warnings", "metrics", "analysis_settings", "logical_scope"):
            self.assertIsNone(payload[field])
        with self.assertRaises(FrozenInstanceError):
            report.source_fingerprint = "changed"

    async def test_versioning_keeps_warnings_and_exposes_declared_media_and_methods(self):
        model = self.model()
        endpoint = model.provider_endpoints[0]
        endpoints = tuple(
            replace(endpoint, file=file, declared_media=media, methods=methods)
            for file, media, methods in (
                ("Html.java", ("text/html;charset=UTF-8",), ("GET",)),
                ("Api.java", ("application/json",), ("POST", "PUT")),
                ("Mixed.java", ("text/html", "application/json"), ("GET",)),
                ("index.html", None, None),
            )
        )
        result = await ApiVersioningValidator().validate(
            replace(model, provider_endpoints=endpoints)
        )
        self.assertEqual(len(result.warnings), 3)
        for endpoint, violation in zip(endpoints[1:], result.violations, strict=True):
            presentation = violation.presentation
            self.assertIsNone(presentation.identity)
            entities = {e.label: e.value for e in presentation.entities}
            self.assertEqual(entities["Methods"], ", ".join(endpoint.methods or ()) or "Unknown")
            self.assertEqual(
                entities["Declared response media"],
                ", ".join(endpoint.declared_media or ()) or "Unknown",
            )
            self.assertEqual("HTML/UI" in entities["Applicability"], endpoint.file == "Html.java")
        from orchestrator.core.results import AnalysisReport

        markdown = MarkdownReporter().render(AnalysisReport((result,)), ReportView.DETAILED)
        self.assertIn("text/html, application/json", markdown)
        self.assertIn("POST, PUT", markdown)
        self.assertNotIn("HTML/UI", markdown)

    async def test_version_prefix_uses_captured_configuration_and_unknown_paths_abstain(self):
        model = self.model()
        configured = replace(
            model, configuration={"provider": {"server.servlet.context-path": "/v2"}}
        )
        self.assertFalse((await ApiVersioningValidator().validate(configured)).violations)
        unknown = replace(
            model, configuration={"provider": {"quarkus.http.root-path": "${MAZE_UNRESOLVED}"}}
        )
        abstained = await ApiVersioningValidator().validate(unknown)
        self.assertFalse(abstained.violations)
        self.assertTrue(any("path prefix" in c.detail for c in abstained.coverage))
        unversioned = replace(model, configuration={"provider": {"quarkus.http.root-path": "/api"}})
        self.assertTrue((await ApiVersioningValidator().validate(unversioned)).violations)
        uncertain = replace(
            model, provider_endpoints=(replace(model.provider_endpoints[0], uncertain=True),)
        )
        result = await ApiVersioningValidator().validate(uncertain)
        self.assertFalse(result.violations)
        self.assertTrue(result.coverage)


class IncompleteEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_engine_keeps_native_findings_and_blocks_ci(self):
        from orchestrator.core.results import AnalysisStatus
        from orchestrator.logical_analysis.contracts.buf_compatibility import (
            BufCompatibilityValidator,
        )
        from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
        from orchestrator.pipeline.analysis import analyze
        from orchestrator.pipeline.models import Pillar
        from orchestrator.pipeline.policy import DecisionPolicy

        model = application_model(
            services=(Service("a", "a"), Service("b", "b")),
            calls=(
                ServiceCall("a", "b", Path("a/Client.java"), 1, "test"),
                ServiceCall("b", "a", Path("b/Client.java"), 1, "test"),
            ),
            topology_failure="Architecture extraction failed; native evidence is partial.",
            buf_failure="Protobuf extraction failed.",
            ingestion_failures=("Architecture extraction failed.", "Protobuf extraction failed."),
        )
        graph = await CyclicDependencyValidator().validate(model)
        self.assertIs(graph.status, AnalysisStatus.INCOMPLETE)
        self.assertTrue(graph.violations)
        proto = await BufCompatibilityValidator().validate(model)
        self.assertIs(proto.status, AnalysisStatus.INCOMPLETE)
        reports = tuple([await analyze(model, pillar) for pillar in Pillar])
        decision = DecisionPolicy().evaluate(reports)
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.operational_failure)


class EvolutionAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_dependent_comparison_keeps_provider_failure(self):
        from orchestrator.core.contracts.generation import GeneratedContract, GenerationInput
        from orchestrator.core.results import AnalysisStatus
        from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator

        schema = {"openapi": "3.0.3", "paths": {"/items": {"get": {}}}}
        generated = GeneratedContract(
            "producer",
            "spring",
            json.dumps(schema),
            (),
            GenerationInput(".", "0" * 64),
            "source-only",
            "/",
            "test",
        )
        unrelated = ContractDocument.from_schema("other", schema)
        model = application_model(
            contracts=(unrelated,),
            baseline_present=True,
            generated_contracts=(generated,),
            baseline_generated_contracts=(generated,),
            provider_failure="Provider extraction incomplete.",
        )
        with patch(
            "orchestrator.logical_analysis.contracts.openapi_diff.compare_openapi",
            new=AsyncMock(return_value=()),
        ) as compare:
            result = await OpenApiDiffValidator().validate(model)
        compare.assert_awaited_once()
        self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
        self.assertEqual(result.failure_reason, model.provider_failure)

    async def test_absent_baseline_contracts_skip_but_unusable_baseline_is_incomplete(self):
        from orchestrator.core.coverage import CoverageIssue, CoverageReason
        from orchestrator.core.results import AnalysisStatus
        from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator

        validator = OpenApiDiffValidator()
        with patch(
            "orchestrator.logical_analysis.contracts.openapi_diff.compare_openapi",
            new=AsyncMock(side_effect=AssertionError("No usable baseline")),
        ) as compare:
            for model in (application_model(), application_model(baseline_present=True)):
                with self.subTest(baseline_present=model.baseline_present):
                    result = await validator.validate(model)
                    self.assertIs(result.status, AnalysisStatus.SKIPPED)
                    self.assertTrue(result.skipped_reason)
                    self.assertIsNone(result.failure_reason)
            gap = CoverageIssue(
                CoverageReason.AMBIGUOUS_SERVICE,
                "old/openapi.json",
                1,
                "Baseline contract ownership is unresolved.",
            )
            result = await validator.validate(
                application_model(baseline_present=True, baseline_contract_coverage=(gap,))
            )
        compare.assert_not_awaited()
        self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
        self.assertTrue(result.failure_reason)
        self.assertIsNone(result.skipped_reason)
        self.assertEqual(result.coverage[0].file, gap.file)

    async def test_source_gaps_without_contract_files_skip_instead_of_failing(self):
        from orchestrator.core.coverage import CoverageIssue, CoverageReason
        from orchestrator.core.results import AnalysisStatus
        from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator

        gaps = (
            CoverageIssue(
                CoverageReason.MISSING_GENERATION_INPUT, "orders", 1, "Prefix unresolved."
            ),
            CoverageIssue(CoverageReason.UNSUPPORTED_SOURCE, "orders/Api.java", 1, "Inherited."),
        )
        result = await OpenApiDiffValidator().validate(
            application_model(baseline_present=True, baseline_contract_coverage=gaps)
        )
        self.assertIs(result.status, AnalysisStatus.SKIPPED)
        self.assertIsNone(result.failure_reason)
        self.assertEqual(len(result.coverage), 2)

    async def test_swagger_two_only_baseline_skips_instead_of_failing(self):
        from orchestrator.core.contracts.openapi_repository import swagger_gap
        from orchestrator.core.results import AnalysisStatus
        from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator

        legacy = swagger_gap("old/swagger.json")
        result = await OpenApiDiffValidator().validate(
            application_model(baseline_present=True, baseline_contract_coverage=(legacy,))
        )
        self.assertIs(result.status, AnalysisStatus.SKIPPED)
        self.assertIsNone(result.failure_reason)
        self.assertIn("Swagger", result.coverage[0].detail)


class CaptureAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_gaps_keep_available_facts_and_block_candidate_or_baseline(self):
        import tempfile

        from orchestrator.pipeline.analysis import analyze
        from orchestrator.pipeline.ingestion import build_application_model
        from orchestrator.pipeline.models import Pillar
        from orchestrator.pipeline.policy import DecisionPolicy

        with tempfile.TemporaryDirectory() as temporary:
            for baseline_bad in (False, True):
                with self.subTest(baseline_bad=baseline_bad):
                    root = Path(temporary)
                    candidate, baseline = root / "candidate", root / "baseline"
                    candidate.mkdir(exist_ok=True)
                    baseline.mkdir(exist_ok=True)
                    for source in (candidate, baseline):
                        (source / "settings.txt").write_text("valid sibling")
                        (source / "notes.md").write_bytes(b"irrelevant Latin-1 \xff")
                    bad = baseline if baseline_bad else candidate
                    (bad / "settings.txt").write_bytes(b"private-secret\xff")
                    facts = ModelValidatorTests().model()
                    with patch(
                        "orchestrator.pipeline.ingestion._extract_facts",
                        new=AsyncMock(return_value=facts),
                    ):
                        model = await build_application_model(candidate, baseline)
                    self.assertEqual(model.rest, facts.rest)
                    self.assertTrue(model.ingestion_failures)
                    gaps = model.baseline_contract_coverage if baseline_bad else model.coverage
                    self.assertTrue(any(g.file == "settings.txt" for g in gaps))
                    reports = tuple([await analyze(model, pillar) for pillar in Pillar])
                    decision = DecisionPolicy().evaluate(reports)
                    self.assertFalse(decision.allowed)
                    self.assertTrue(decision.operational_failure)
                    self.assertNotIn("private-secret", json.dumps([r.to_dict() for r in reports]))

    async def test_unusable_required_input_returns_safe_incomplete_model(self):
        import tempfile

        from orchestrator.pipeline.analysis import analyze
        from orchestrator.pipeline.ingestion import build_application_model
        from orchestrator.pipeline.models import Pillar, PillarStatus

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            (source / "pom.xml").write_bytes(b"private-secret\xff")
            (source / "valid.txt").write_text("valid sibling")
            with patch(
                "orchestrator.pipeline.ingestion._extract_facts",
                new=AsyncMock(side_effect=ValueError("private-secret must not escape")),
            ):
                model = await build_application_model(source)
            self.assertEqual(model.source_files, {"valid.txt": "valid sibling"})
            self.assertEqual(
                model.source_hashes,
                {
                    "pom.xml": hashlib.sha256(b"private-secret\xff").hexdigest(),
                    "valid.txt": hashlib.sha256(b"valid sibling").hexdigest(),
                },
            )
            self.assertEqual([g.file for g in model.coverage], ["pom.xml"])
            self.assertTrue(model.extraction_failure)
            self.assertTrue(model.provider_failure)
            self.assertTrue(model.topology_failure)
            self.assertTrue(model.buf_failure)
            report = await analyze(model, Pillar.LOGICAL)
            self.assertIs(report.status, PillarStatus.INCOMPLETE)
            self.assertTrue(all(row.failure_reason for row in report.analysis.results))
            self.assertNotIn("private-secret", json.dumps(report.to_dict()))
            import asyncio

            with patch(
                "orchestrator.pipeline.ingestion._extract_facts",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await build_application_model(source)
            (source / "pom.xml").write_text("<project/>")
            with patch(
                "orchestrator.pipeline.ingestion._extract_facts",
                new=AsyncMock(side_effect=ValueError("independent failure")),
            ):
                model = await build_application_model(source)
            self.assertEqual(model.extraction_failure, "Extraction failed (ValueError).")


class CapturedProtoTests(unittest.TestCase):
    def test_native_proto_reuses_captured_text_without_traversal_or_source_reads(self):
        import tempfile

        from orchestrator.core.analysis.proto_declarations import ProtoDeclarations
        from orchestrator.core.contracts.protobuf import extract_protobuf
        from orchestrator.core.coverage import CoverageReason

        sources = {
            "app/valid.proto": 'syntax="proto3"; package sample; message Item { string id=1; }',
            "app/nested.proto": 'syntax="proto3"; package sample; message Item {}',
            "app/nested/a.proto": 'syntax="proto3"; package sample; message Item {}',
            "app/legacy.proto": 'syntax="proto2"; package sample; message Item { optional string id=1; }',
            "app/edition.proto": 'edition="2023"; package sample; message Item { string id=1; }',
            "app/import.proto": 'syntax="proto3"; package sample; import "other.proto";',
            "unowned.proto": 'syntax="proto3"; package sample; message Item {}',
            "app/tests/ignored.proto": "not protobuf",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            services = (Service("app", "app"),)
            for name, text in sources.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            expected = extract_protobuf(root, services)
            with (
                patch.object(Path, "rglob", side_effect=AssertionError("Use captured paths")),
                patch.object(Path, "read_text", side_effect=AssertionError("Use captured text")),
            ):
                actual = extract_protobuf(root, services, source_files=sources)
            self.assertEqual(actual, expected)
            self.assertEqual(
                [c.file for c in actual.contracts],
                ["app/nested/a.proto", "app/nested.proto", "app/valid.proto"],
            )
            self.assertEqual(len(actual.coverage), 4)
            self.assertEqual(
                {issue.file: issue.reason for issue in actual.coverage},
                {
                    "app/legacy.proto": CoverageReason.UNSUPPORTED,
                    "app/edition.proto": CoverageReason.UNSUPPORTED,
                    "app/import.proto": CoverageReason.UNSUPPORTED,
                    "unowned.proto": CoverageReason.AMBIGUOUS_SERVICE,
                },
            )
            for name in ("app/legacy.proto", "app/edition.proto"):
                declaration = ProtoDeclarations.parse(sources[name])
                self.assertTrue(declaration.has_syntax)
                self.assertTrue(declaration.has_package)
