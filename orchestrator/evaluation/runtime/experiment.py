"""Explicit opt-in runtime experiments, never imported by the static pipeline."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import yaml

from orchestrator.core.contracts.oasdiff import require_internal_refs
from orchestrator.evaluation.runtime.provenance import (
    Verification,
    VerificationStatus,
    checkout_provenance,
)
from orchestrator.evaluation.runtime.traces import read_traces
from orchestrator.pipeline.preparation.identity import fingerprint, rules_fingerprint


def _junit_outcome(report: Path, exit_code: int) -> tuple[str, str | None]:
    """Accept success only from consistent JUnit counts and executed test cases."""
    if exit_code not in {0, 1}:
        return "incomplete", f"Schemathesis exited with unsupported code {exit_code}"
    if not report.is_file():
        return "incomplete", "JUnit report is missing"
    try:
        document = ET.fromstring(report.read_text())
        if document.tag not in {"testsuite", "testsuites"}:
            return "incomplete", "JUnit report root must be testsuite or testsuites"
        suites = tuple(document.iter("testsuite"))
        if not suites:
            return "incomplete", "JUnit report contains no test suites"
        parents = {child: parent for parent in document.iter() for child in parent}
        cases = tuple(document.iter("testcase"))
        outcomes: dict[ET.Element, str] = {}
        for case in cases:
            if parents[case].tag != "testsuite":
                return "incomplete", "JUnit test cases must belong directly to a test suite"
            flags = [tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None]
            if len(flags) > 1:
                return "incomplete", "JUnit test case has conflicting outcomes"
            outcomes[case] = flags[0] if flags else "passed"
        for suite in document.iter():
            if suite.tag not in {"testsuite", "testsuites"}:
                continue
            if suite is not document and parents[suite].tag not in {"testsuite", "testsuites"}:
                return "incomplete", "JUnit suite nesting is invalid"
            children = tuple(suite.iter("testcase"))
            counts = {
                "tests": len(children),
                "failures": sum(outcomes[case] == "failure" for case in children),
                "errors": sum(outcomes[case] == "error" for case in children),
                "skipped": sum(outcomes[case] == "skipped" for case in children),
            }
            if suite.tag == "testsuite" and "tests" not in suite.attrib:
                return "incomplete", "JUnit test suite is missing its tests count"
            for name, actual in counts.items():
                if name in suite.attrib:
                    declared = int(suite.attrib[name])
                    if declared < 0 or declared != actual:
                        return "incomplete", f"JUnit {name} count does not match its test cases"
        if not cases:
            return "incomplete", "JUnit report contains no test cases"
        if not any(outcome != "skipped" for outcome in outcomes.values()):
            return "incomplete", "JUnit report contains no non-skipped executed test cases"
        if "error" in outcomes.values():
            return "incomplete", "JUnit report contains test errors"
        if "failure" in outcomes.values():
            return "failed_tests", "JUnit report contains test failures"
        if exit_code != 0:
            return "incomplete", "Schemathesis failed without JUnit test failures"
        return "passed", None
    except (ET.ParseError, ValueError, OSError) as exc:
        return "incomplete", f"JUnit report could not be validated: {exc}"


def main() -> int:
    parser = argparse.ArgumentParser(prog="runtime.py", description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--schema", required=True, type=Path)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--environment", required=True, help="Controlled deployment/environment identifier"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--max-examples", type=int, default=50)
    parser.add_argument(
        "--traces",
        type=Path,
        help="Optional OTLP JSON trace snapshot from an instrumented experiment",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually contact the already running controlled deployment",
    )
    args = parser.parse_args()
    source, schema, output = args.source.resolve(), args.schema.resolve(), args.output.resolve()
    if not source.is_dir() or not schema.is_file() or not schema.is_relative_to(source):
        parser.error("Schema must be an existing file inside the source checkout")
    if output.is_relative_to(source) or args.repetitions < 1 or args.max_examples < 1:
        parser.error("Use output outside source and positive repetitions/max-examples")
    url = urlsplit(args.base_url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
        parser.error("Provide an HTTP(S) deployment URL without embedded credentials")
    spec = yaml.safe_load(schema.read_text())
    require_internal_refs(spec)
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        parser.error("Supply a bundled local OpenAPI specification")
    plan = {
        "execution_requested": args.execute,
        "revision": args.revision,
        "environment": args.environment,
        "base_url": args.base_url,
        "seed": args.seed,
        "repetitions": args.repetitions,
        "max_examples": args.max_examples,
        "scope": "Controlled REST experiment; observed traces are partial evidence, not general accuracy or energy measurements.",
    }
    if not args.execute:
        print(json.dumps(plan, indent=2))
        return 0
    executable = shutil.which("schemathesis")
    if executable is None:
        parser.error("Install the optional evaluation extra: uv sync --locked --extra evaluation")
    output.mkdir(parents=True, exist_ok=False)
    snapshot = output / "schema.json"
    snapshot.write_text(json.dumps(spec, sort_keys=True))
    config = output / "schemathesis.toml"
    config.write_text("")
    source_hash = fingerprint(source)
    schema_hash = hashlib.sha256(schema.read_bytes()).hexdigest()
    checkout = checkout_provenance(source, args.revision)
    deployment = Verification(
        VerificationStatus.UNAVAILABLE,
        "The already-running deployment has no independently verified identity in this experiment.",
    )
    inadmissible = checkout.reason if checkout.status is VerificationStatus.MISMATCH else None
    rows = []
    for index in range(args.repetitions):
        if inadmissible:
            rows.append(
                {
                    "run": index + 1,
                    "exit_code": None,
                    "status": "incomplete",
                    "reason": inadmissible,
                    "elapsed_seconds": 0.0,
                }
            )
            continue
        command = [
            executable,
            "--config-file",
            str(config),
            "run",
            str(snapshot),
            "--url",
            args.base_url,
            "--seed",
            str(args.seed),
            "--max-examples",
            str(args.max_examples),
            "--report",
            "junit",
            "--report-junit-path",
            str(output / f"run-{index + 1}.xml"),
            "--no-color",
        ]
        started = perf_counter()
        try:
            completed = subprocess.run(command, cwd=output, capture_output=True, timeout=600)
        except subprocess.TimeoutExpired as exc:
            (output / f"run-{index + 1}.log").write_bytes((exc.stdout or b"") + (exc.stderr or b""))
            rows.append(
                {
                    "run": index + 1,
                    "exit_code": None,
                    "status": "incomplete",
                    "reason": "Schemathesis timed out",
                    "elapsed_seconds": perf_counter() - started,
                }
            )
            continue
        except OSError as exc:
            (output / f"run-{index + 1}.log").write_text(str(exc) + "\n")
            rows.append(
                {
                    "run": index + 1,
                    "exit_code": None,
                    "status": "incomplete",
                    "reason": str(exc),
                    "elapsed_seconds": perf_counter() - started,
                }
            )
            continue
        (output / f"run-{index + 1}.log").write_bytes(completed.stdout + completed.stderr)
        report = output / f"run-{index + 1}.xml"
        status, reason = _junit_outcome(report, completed.returncode)
        rows.append(
            {
                "status": status,
                "reason": reason,
                "run": index + 1,
                "exit_code": completed.returncode,
                "elapsed_seconds": perf_counter() - started,
            }
        )
    try:
        if fingerprint(source) != source_hash:
            inadmissible = "Source changed during runtime evaluation."
    except (OSError, ValueError) as exc:
        inadmissible = f"Source could not be verified after runtime evaluation: {exc}"
    checkout_after = checkout_provenance(source, args.revision)
    if checkout_after != checkout and inadmissible is None:
        inadmissible = "Source checkout changed during runtime evaluation."
    if inadmissible:
        for row in rows:
            row["observed_status"] = row["status"]
            row.update(status="incomplete", reason=inadmissible)
    admissibility = (
        Verification(VerificationStatus.MISMATCH, inadmissible) if inadmissible else deployment
    )
    trace_evidence = None
    if args.traces:
        try:
            trace_bytes = args.traces.read_bytes()
            trace_snapshot = output / "traces.jsonl"
            trace_snapshot.write_bytes(trace_bytes)
            trace_evidence = {
                "fingerprint": hashlib.sha256(trace_bytes).hexdigest(),
                **asdict(read_traces(trace_snapshot)),
            }
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            reason = f"Trace evidence is incomplete: {exc}"
            trace_evidence = {"status": "incomplete", "reason": reason}
            for row in rows:
                row.setdefault("observed_status", row["status"])
                row.update(status="incomplete", reason=reason)
    evidence = {
        **plan,
        "schema_version": 2,
        "source_fingerprint": source_hash,
        "schema_fingerprint": schema_hash,
        "checkout": asdict(checkout),
        "checkout_after": asdict(checkout_after),
        "deployment": asdict(deployment),
        "admissibility": asdict(admissibility),
        "analyzer_fingerprint": rules_fingerprint(),
        "schemathesis_version": version("schemathesis"),
        "platform": platform.platform(),
        "runs": rows,
        "trace_observations": trace_evidence,
    }
    (output / "runtime.json").write_text(json.dumps(evidence, indent=2) + "\n")
    return int(any(row["status"] != "passed" for row in rows))
