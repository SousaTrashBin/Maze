"""CLI failure publication and enforcement are independent of analyzer details."""

import asyncio
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.results import Severity, Violation
from orchestrator.core.tooling.execution import timed
from orchestrator.pipeline.cli import execute, main, parser
from tests.support.models import application_model
from tests.support.reports import reports


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_yaml_alias_limit_is_reported_with_or_without_selected_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "application.yaml").write_text("app: &app {port: 80}\ncopy: *app\n")
            (source / "selected.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "fixture",
                        "sources": ["application.yaml"],
                        "routes": [],
                        "services": [
                            {
                                "root": ".",
                                "framework": "spring",
                                "profile": "prod",
                                "config_files": ["application.yaml"],
                                "environment": {},
                            }
                        ],
                    }
                )
            )

            for selection in ([], ["--deployment-context", "selected.json"]):
                with (
                    self.subTest(selection=selection),
                    patch("orchestrator.core.yaml_input.MAX_ALIAS_NODES", 2),
                    patch(
                        "orchestrator.pipeline.ingestion.run_semgrep_many", new_callable=AsyncMock
                    ) as scan,
                    redirect_stdout(StringIO()),
                ):
                    from orchestrator.core.tooling.semgrep import SemgrepScan

                    async def no_matches(target, rules, *, cache):
                        cache.scans.update((rule.name, SemgrepScan(())) for rule in rules)

                    scan.side_effect = no_matches
                    output = root / f"report-{len(selection)}"
                    args = parser().parse_args(
                        ["run", "--target", str(source), "--output", str(output), *selection]
                    )
                    self.assertEqual(await execute(args), 1)
                    payload = json.loads((output / "report.json").read_text())
                    self.assertTrue(payload["decision"]["operational_failure"])
                    logical = next(r for r in payload["reports"] if r["pillar"] == "logical")
                    self.assertEqual(logical["status"], "INCOMPLETE")
                    self.assertFalse(logical["coverage_complete"])
                    self.assertIn("YAML alias expansion", logical["reason"])

    async def test_oversized_yaml_is_never_reported_as_clean(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "application.yaml").write_text("port: 8080\n")
            output = root / "report"
            args = parser().parse_args(["run", "--target", str(source), "--output", str(output)])
            with patch("orchestrator.core.capture.MAX_FILE_BYTES", 4), redirect_stdout(StringIO()):
                self.assertEqual(await execute(args), 1)
            payload = json.loads((output / "report.json").read_text())
            self.assertTrue(payload["decision"]["operational_failure"])
            logical = next(r for r in payload["reports"] if r["pillar"] == "logical")
            self.assertEqual(logical["status"], "INCOMPLETE")
            self.assertFalse(logical["coverage_complete"])
            self.assertIn("16 MiB per-file limit", logical["reason"])

    async def test_timing_output_cannot_write_into_candidate_or_baseline_even_on_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for tree in ("candidate", "baseline"):
                timing = root / tree / "timings"
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(root / "candidate"),
                        "--baseline",
                        str(root / "baseline"),
                        "--output",
                        str(root / (tree + "-reports")),
                        "--view",
                        "debug",
                    ]
                )
                with (
                    patch.dict(os.environ, {"MAZE_TIMINGS_DIR": str(timing)}),
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model", new=AsyncMock()
                    ) as ingest,
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(await execute(args), 1)
                ingest.assert_not_called()
                self.assertFalse((root / tree).exists())

    async def test_debug_writes_step_timings_without_changing_machine_report(self):
        async def ingest(*args, **kwargs):
            with timed("pipeline.capture"):
                return application_model(target_name="fixture")

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ):
            os.environ.pop("MAZE_TIMINGS_DIR", None)
            root = Path(temporary)
            payloads = []
            for view in ("overview", "debug"):
                output = root / view
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(root / "source"),
                        "--output",
                        str(output),
                        "--view",
                        view,
                        "--no-color",
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        side_effect=ingest,
                    ),
                    patch(
                        "orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())
                    ),
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(await execute(args), 0)
                payloads.append(json.loads((output / "report.json").read_text()))
            self.assertEqual(*payloads)
            self.assertFalse((root / "overview/performance").exists())
            records = [
                json.loads(line)
                for path in (root / "debug/performance").glob("*.jsonl")
                for line in path.read_text().splitlines()
            ]
            self.assertEqual(
                {r["name"] for r in records},
                {"pipeline.capture", "pipeline.ingestion", "pipeline.analysis"},
            )
            self.assertTrue(all(r["status"] == "ok" for r in records))

    async def test_omitted_output_keeps_failed_reports_in_a_unique_printed_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outputs = []
            for _ in range(2):
                args = parser().parse_args(["run", "--target", str(root / "source")])
                self.assertIsNone(args.output)
                text = StringIO()
                with (
                    patch("orchestrator.pipeline.cli.tempfile.gettempdir", return_value=str(root)),
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(side_effect=ValueError("bad input")),
                    ),
                    redirect_stdout(text),
                ):
                    self.assertEqual(await execute(args), 1)
                directories = set(root.glob("maze-reports-*")) - set(outputs)
                self.assertEqual(len(directories), 1)
                output = directories.pop()
                outputs.append(output)
                self.assertIn(output.name, text.getvalue())
                for name in ("report.json", "report.txt", "summary.md"):
                    self.assertTrue((output / name).is_file())
                payload = json.loads((output / "report.json").read_text())
                self.assertTrue(payload["decision"]["operational_failure"])
            self.assertNotEqual(*outputs)
            self.assertTrue((outputs[0] / "report.json").is_file())

    async def test_unsafe_default_output_is_rejected_before_allocation_or_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for tree in ("candidate", "baseline"):
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(root / "candidate"),
                        "--baseline",
                        str(root / "baseline"),
                    ]
                )
                with (
                    self.subTest(tree=tree),
                    patch(
                        "orchestrator.pipeline.cli.tempfile.gettempdir",
                        return_value=str(root / tree / "tmp"),
                    ),
                    patch("orchestrator.pipeline.cli.tempfile.mkdtemp") as allocate,
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model", new=AsyncMock()
                    ) as capture,
                    self.assertRaisesRegex(ValueError, "choose --output"),
                ):
                    await execute(args)
                allocate.assert_not_called()
                capture.assert_not_called()
                self.assertEqual(list(root.iterdir()), [])

    async def test_report_mode_suppresses_findings_but_never_operational_failure(self):
        model = application_model(target_name="fixture")
        finding = Violation(
            severity=Severity.ERROR,
            file="Client.java",
            line_number=1,
            line_content="call()",
            issue="Mismatch",
        )
        for mode, failure, severity, expected in (
            ("enforce", None, Severity.ERROR, 1),
            ("report", None, Severity.ERROR, 0),
            ("enforce", None, Severity.WARNING, 0),
            ("report", None, Severity.WARNING, 0),
            ("enforce", "Scanner failed", Severity.ERROR, 1),
            ("report", "Scanner failed", Severity.ERROR, 1),
        ):
            with (
                self.subTest(mode=mode, failure=failure),
                tempfile.TemporaryDirectory() as temporary,
            ):
                directory = Path(temporary)
                target = directory / "source"
                target.mkdir()
                result = reports(
                    failure=failure,
                    finding=None if failure else replace(finding, severity=severity),
                )
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(target),
                        "--output",
                        str(directory / "reports"),
                        "--policy-mode",
                        mode,
                        "--no-color",
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=model),
                    ),
                    patch("orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=result)),
                ):
                    self.assertEqual(await execute(args), expected)
                saved = json.loads((directory / "reports/report.json").read_text())
                self.assertEqual(
                    saved["decision"]["allowed"], failure is None and severity is Severity.WARNING
                )
                self.assertEqual(saved["decision"]["operational_failure"], failure is not None)
                self.assertEqual(saved["analysis_complete"], failure is None)

    async def test_required_coverage_fails_in_both_policy_modes(self):
        for mode, strict, expected in (
            ("report", False, 0),
            ("enforce", False, 0),
            ("report", True, 1),
            ("enforce", True, 1),
        ):
            with self.subTest(mode=mode, strict=strict), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(directory / "source"),
                        "--output",
                        str(directory / "reports"),
                        "--policy-mode",
                        mode,
                        *(["--require-complete-coverage"] if strict else []),
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=application_model()),
                    ),
                    patch(
                        "orchestrator.pipeline.cli.analyze",
                        new=AsyncMock(side_effect=reports(skip="Coverage unavailable")),
                    ),
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(await execute(args), expected)
                saved = json.loads((directory / "reports/report.json").read_text())
                self.assertTrue(saved["analysis_complete"])
                self.assertFalse(saved["coverage_complete"])
                self.assertEqual(saved["decision"]["allowed"], not strict)

    async def test_capture_limit_message_is_published(self):
        with tempfile.TemporaryDirectory() as temporary, redirect_stdout(StringIO()) as terminal:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "private-name.py").write_text("data")
            args = parser().parse_args(
                [
                    "run",
                    "--target",
                    str(source),
                    "--output",
                    str(root / "reports"),
                ]
            )
            with patch("orchestrator.core.capture.MAX_TOTAL_BYTES", 1):
                self.assertEqual(await execute(args), 1)
            message = "Capture exceeds the 512 MiB total input limit."
            self.assertIn(message, terminal.getvalue())
            report = (root / "reports/report.json").read_text()
            self.assertIn(message, report)
            self.assertNotIn("private-name.py", report)

    async def test_ingestion_failure_publishes_safe_diagnostics_in_report_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "source").mkdir()
            args = parser().parse_args(
                [
                    "run",
                    "--target",
                    str(root / "source"),
                    "--output",
                    str(root / "reports"),
                    "--policy-mode",
                    "report",
                ]
            )
            with patch(
                "orchestrator.pipeline.ingestion.build_application_model",
                new=AsyncMock(side_effect=ValueError("password=secret-input-value")),
            ):
                self.assertEqual(await execute(args), 1)
            saved = (root / "reports/report.json").read_text()
            self.assertNotIn("secret-input-value", saved)
            self.assertIn("ValueError", saved)
            self.assertEqual(len(json.loads(saved)["reports"]), 3)

    async def test_missing_target_is_named_without_publishing_its_location(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = parser().parse_args(
                ["run", "--target", str(root / "absent"), "--output", str(root / "reports")]
            )
            with redirect_stdout(StringIO()):
                self.assertEqual(await execute(args), 1)
            saved = (root / "reports/report.json").read_text()
            self.assertIn("Target folder not found.", saved)
            self.assertNotIn(str(root.resolve()), saved)

    async def test_unreadable_folders_are_not_reported_as_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "locked").mkdir()
            args = parser().parse_args(
                ["run", "--target", str(root / "locked"), "--output", str(root / "reports")]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(side_effect=ValueError("denied")),
                ),
                patch("orchestrator.pipeline.cli.S_ISDIR", side_effect=PermissionError),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(await execute(args), 1)
            saved = (root / "reports/report.json").read_text()
            self.assertIn("Analysis failed (ValueError).", saved)
            self.assertNotIn("not found", saved)

    async def test_reports_cannot_modify_candidate_or_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for option in ("--target", "--baseline"):
                target, baseline = root / "candidate", root / "baseline"
                selected = target if option == "--target" else baseline
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(target),
                        "--baseline",
                        str(baseline),
                        "--output",
                        str(selected / "reports"),
                    ]
                )
                with self.assertRaisesRegex(ValueError, "outside"):
                    await execute(args)

    async def test_cancellation_publishes_incomplete_reports_and_propagates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = parser().parse_args(
                [
                    "run",
                    "--target",
                    str(root / "source"),
                    "--output",
                    str(root / "reports"),
                ]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
                self.assertRaises(asyncio.CancelledError),
            ):
                await execute(args)
            payload = json.loads((root / "reports/report.json").read_text())
            self.assertFalse(payload["analysis_complete"])
            self.assertTrue(payload["decision"]["operational_failure"])

    async def test_existing_results_are_rejected_before_capture_and_preserved(self):
        for filename in ("report.json", "report.txt", "summary.md"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "reports"
                output.mkdir()
                if filename == "summary.md":
                    external = root / "source.txt"
                    external.write_text("previous invocation")
                    (output / filename).symlink_to(external)
                else:
                    (output / filename).write_text("previous invocation")
                args = parser().parse_args(
                    ["run", "--target", str(root / "source"), "--output", str(output)]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=application_model()),
                    ) as capture,
                    patch(
                        "orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())
                    ),
                    patch(
                        "orchestrator.pipeline.cli.write_report",
                        side_effect=RuntimeError("Injected publication failure"),
                    ),
                ):
                    with self.assertRaises(FileExistsError):
                        await execute(args)
                capture.assert_not_awaited()
                self.assertEqual((output / filename).read_text(), "previous invocation")

    async def test_initial_action_summary_is_allowed_and_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "reports"
            output.mkdir()
            (output / "summary.md").write_text("# MAZE analysis did not finish\n")
            args = parser().parse_args(
                ["run", "--target", str(root / "source"), "--output", str(output)]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(return_value=application_model()),
                ),
                patch("orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())),
            ):
                self.assertEqual(await execute(args), 0)
            self.assertEqual(
                {p.name for p in output.iterdir()}, {"report.json", "report.txt", "summary.md"}
            )
            self.assertNotIn("did not finish", (output / "summary.md").read_text())
            self.assertEqual([p.name for p in root.iterdir()], ["reports"])

    async def test_publication_and_console_failures_fail_report_mode_without_accepting_json(self):
        for function in ("write_report", "render_run"):
            with self.subTest(function=function), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "reports"
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(root / "source"),
                        "--output",
                        str(output),
                        "--policy-mode",
                        "report",
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=application_model()),
                    ),
                    patch(
                        "orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())
                    ),
                    patch(
                        "orchestrator.pipeline.cli." + function,
                        side_effect=RuntimeError("password=secret-publication-value"),
                    ),
                ):
                    self.assertEqual(await execute(args), 1)
                self.assertFalse((output / "report.json").exists())
                summary = (output / "summary.md").read_text()
                self.assertIn("incomplete", summary.lower())
                self.assertIn("RuntimeError", summary)
                self.assertNotIn("secret-publication-value", summary)

    async def test_cancellation_survives_failure_to_publish_its_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "reports"
            args = parser().parse_args(
                ["run", "--target", str(root / "source"), "--output", str(output)]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
                patch(
                    "orchestrator.pipeline.cli.write_report",
                    side_effect=OSError("private write detail"),
                ),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await execute(args)
            self.assertFalse((output / "report.json").exists())
            self.assertIn("OSError", (output / "summary.md").read_text())


class PublicCommandTests(unittest.TestCase):
    def test_only_documented_run_settings_are_accepted_with_default_enforcement(self):
        base = ["run", "--target", "/source", "--output", "/reports"]
        default = parser().parse_args(base)
        self.assertEqual(default.stage, "run")
        self.assertEqual(default.policy_mode, "enforce")
        configured = parser().parse_args(
            base
            + [
                "--baseline",
                "/baseline",
                "--deployment-context",
                "context.json",
                "--view",
                "debug",
                "--no-color",
                "--chain-length",
                "3",
                "--hub-degree",
                "1",
                "--require-complete-coverage",
                "--policy-mode",
                "report",
            ]
        )
        self.assertEqual(configured.baseline, Path("/baseline"))
        self.assertEqual(configured.deployment_context, Path("context.json"))
        self.assertEqual(configured.view.value, "debug")
        self.assertTrue(configured.no_color)
        self.assertEqual((configured.chain_length, configured.hub_degree), (3, 1))
        self.assertTrue(configured.require_complete_coverage)
        self.assertEqual(configured.policy_mode, "report")

    def test_retired_commands_options_and_abbreviations_are_rejected(self):
        base = ["run", "--target", "/source", "--output", "/reports"]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser().parse_args(base + ["--include-supporting-checks"])
        for command in ("prepare", "analyze", "gate", "scan", "native"):
            with self.subTest(command=command):
                with (
                    redirect_stderr(StringIO()) as error,
                    self.assertRaises(SystemExit) as parser_exit,
                ):
                    parser().parse_args([command, "--target", "/source", "--output", "/reports"])
                self.assertEqual(parser_exit.exception.code, 2)
                self.assertIn("invalid choice", error.getvalue())
        for option in (
            "--groups",
            "--group",
            "--native",
            "--extraction-mode",
            "--prepare-target",
            "--target-build",
            "--build",
            "--generator",
            "--generation-manifest",
            "--classpath",
            "--bytecode",
            "--smallrye",
            "--scenario",
            "--scenario-matrix",
            "--affected-services",
            "--baseline-ref",
            "--fetch-baseline",
            "--ta",
            "--out",
        ):
            with self.subTest(option=option):
                with (
                    redirect_stderr(StringIO()) as error,
                    self.assertRaises(SystemExit) as parser_exit,
                ):
                    parser().parse_args(base + [option, "unused"])
                self.assertEqual(parser_exit.exception.code, 2)
                self.assertIn("unrecognized arguments", error.getvalue())

    def test_public_main_returns_130_for_cancellation_and_interrupt(self):
        for signal in (asyncio.CancelledError, KeyboardInterrupt):
            with (
                self.subTest(signal=signal.__name__),
                patch("orchestrator.pipeline.cli.execute", new=AsyncMock(side_effect=signal)),
            ):
                self.assertEqual(main(["run", "--target", "/source", "--output", "/reports"]), 130)
