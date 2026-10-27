"""Run the controlled Java fixture pilot separately from static validation."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from orchestrator.core.source import SNAPSHOT_IGNORED, contained, source_identity
from orchestrator.core.tooling.toolchain import ROOT, tool_command
from orchestrator.evaluation.runtime.provenance import (
    CheckoutProvenance,
    InputSnapshot,
    Verification,
    VerificationStatus,
    checkout_provenance,
    listener_provenance,
)


@dataclass(frozen=True)
class PilotCase:
    name: str
    framework: str
    source: Path
    overlay: Path | None
    url: str
    oracle: str
    deployment: str
    generation: str
    static_rule_id: str | None
    request: dict[str, Any]
    expected: dict[str, Any]
    build: tuple[str, ...]
    provider: tuple[str, ...]
    consumer: tuple[str, ...]


def load_cases(manifest: Path) -> tuple[tuple[PilotCase, ...], tuple[int, ...]]:
    manifest = manifest.resolve()
    value = json.loads(manifest.read_text())
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or value.get("seeds") != [42, 43, 44]
    ):
        raise ValueError("Pilot requires schema 1 and the predeclared seed schedule")
    if not isinstance(value.get("cases"), list):
        raise ValueError("Pilot requires a case array")
    cases = []
    names = set()
    for row in value["cases"]:
        if not isinstance(row, dict) or not isinstance(row.get("base_url"), str):
            raise ValueError("Pilot case must declare a URL")
        request, expected = row.get("request"), row.get("expected")
        if (
            not isinstance(request, dict)
            or request.get("method") != "POST"
            or request.get("path") not in {"/api/items", "/items"}
            or request.get("body") != {"value": "not-a-number"}
            or not isinstance(expected, dict)
            or type(expected.get("status")) is not int
            or not 100 <= expected["status"] < 600
            or type(expected.get("decoded")) is not bool
            or type(expected.get("static_compatible")) is not bool
            or type(expected.get("consumer_exit")) is not int
            or expected["consumer_exit"] not in {0, 1}
            or expected.get("value") is not None
            and not isinstance(expected["value"], str)
        ):
            raise ValueError("Pilot request or expected observation is malformed")
        name, url = row["id"], urlsplit(row["base_url"])
        if (
            not isinstance(name, str)
            or name in names
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
            or row.get("framework") not in {"spring", "quarkus"}
            or url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or not url.port
            or url.username is not None
            or url.password is not None
            or url.path not in {"", "/"}
            or bool(url.query)
            or bool(url.fragment)
        ):
            raise ValueError("Pilot requires unique cases and loopback-only HTTP URLs")
        names.add(name)
        source = contained(manifest.parent, row["source"])
        overlay = contained(manifest.parent, row["overlay"]) if row["overlay"] else None
        if not source.is_dir() or overlay is not None and not overlay.is_dir():
            raise ValueError("Pilot source and overlay must exist")
        if any(not isinstance(row[k], list) for k in ("build", "provider", "consumer")):
            raise ValueError("Pilot commands must be argument arrays")
        commands = [tuple(row[k]) for k in ("build", "provider", "consumer")]
        if any(not c or not all(isinstance(a, str) and a for a in c) for c in commands):
            raise ValueError("Pilot commands must be nonempty argument lists")
        cases.append(
            PilotCase(
                name,
                row["framework"],
                source,
                overlay,
                row["base_url"],
                row["oracle"],
                row["deployment"],
                row["generation"],
                row.get("static_rule_id"),
                row["request"],
                row["expected"],
                *commands,
            )
        )
    if not cases:
        raise ValueError("Pilot contains no cases")
    return tuple(cases), tuple(value["seeds"])


def _artifacts(build: Path) -> dict[str, str]:
    return {
        p.relative_to(build).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(build.rglob("*"))
        if p.is_file() and "target" in p.relative_to(build).parts
    }


def verify_experiment(
    evidence: dict[str, Any], identity: str, seed: int, url: str, exit_code: int
) -> str:
    runs = evidence.get("runs")
    admissibility = Verification.from_dict(evidence.get("admissibility"))
    checkout = CheckoutProvenance.from_dict(evidence.get("checkout"))
    checkout_after = CheckoutProvenance.from_dict(evidence.get("checkout_after"))
    deployment = Verification.from_dict(evidence.get("deployment"))
    if (
        evidence.get("schema_version") != 2
        or evidence.get("execution_requested") is not True
        or evidence.get("source_fingerprint") != identity
        or evidence.get("seed") != seed
        or evidence.get("base_url") != url
        or evidence.get("repetitions") != 1
        or not isinstance(runs, list)
        or len(runs) != 1
        or not isinstance(runs[0], dict)
        or any(
            observation.status is VerificationStatus.MISMATCH
            for observation in (admissibility, checkout, checkout_after, deployment)
        )
        or checkout != checkout_after
        or admissibility.status is VerificationStatus.VERIFIED
        and any(
            observation.status is not VerificationStatus.VERIFIED
            for observation in (checkout, checkout_after, deployment)
        )
    ):
        raise ValueError("Generated experiment identity or run inventory is inconsistent")
    status = runs[0].get("status")
    if (
        runs[0].get("run") != 1
        or status not in {"passed", "failed_tests"}
        or exit_code != int(status != "passed")
        or runs[0].get("exit_code") not in ({0} if status == "passed" else {0, 1})
    ):
        raise ValueError("Generated experiment is incomplete or its exit status disagrees")
    return str(status)


async def static_observation(case: PilotCase, source: Path, destination: Path) -> dict[str, Any]:
    from orchestrator.core.analysis.policy import ExtractionMode
    from orchestrator.core.contracts.generation import ContractSource
    from orchestrator.core.results import Severity
    from orchestrator.evaluation.static.manifest import Detector, ExpectedFinding, LabeledCase
    from orchestrator.evaluation.static.results import CaseResult, count_case
    from orchestrator.logical_analysis.contracts.rest_compatibility import (
        RestCompatibilityValidator,
    )
    from orchestrator.pipeline.preparation.coordinator import prepare

    started = time.perf_counter()
    prepared = await prepare(
        source,
        extraction_mode=ExtractionMode.NATIVE,
        generate_providers=True,
        generation_manifest=contained(source, case.generation),
        deployment_manifest=contained(source, case.deployment),
        contract_source=ContractSource.GENERATED,
    )
    result = await RestCompatibilityValidator().validate_context(prepared.analysis_context())
    file = "consumer/src/main/java/pilot/" + (
        "Consumer.java" if case.framework == "spring" else "Client.java"
    )
    labels = (
        (ExpectedFinding(rule_id=case.static_rule_id, severity=Severity.ERROR, file=file),)
        if case.static_rule_id
        else ()
    )
    labeled = LabeledCase(
        case.name,
        source,
        Detector.REST,
        labels,
        (),
        "Frozen source mutation with independent runtime protocol witnesses.",
        (case.framework,),
    )
    evidence = CaseResult(
        labeled,
        result,
        source_identity(source),
        time.perf_counter() - started,
        count_case(labeled, result),
    ).to_dict()
    prepared.save(destination / "prepared")
    (destination / "static.json").write_text(json.dumps(evidence, indent=2) + "\n")
    return evidence


def _http(case: PilotCase) -> dict[str, Any]:
    body = json.dumps(case.request["body"]).encode()
    request = urllib.request.Request(
        case.url + case.request["path"],
        data=body,
        method=case.request["method"],
        headers={"Content-Type": "application/json"},
    )
    try:
        response = urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError as response_error:
        response = response_error
    with response:
        return {
            "request": case.request,
            "status": response.status,
            "response": response.read().decode("utf-8", errors="replace"),
        }


def _verify_listener(
    process: subprocess.Popen[bytes], host: str, port: int, directory: Path
) -> None:
    if process.poll() is not None:
        raise ValueError("Provider exited before observation")
    observed = listener_provenance(host, port, process.pid)
    (directory / "listener.json").write_text(json.dumps(asdict(observed), indent=2) + "\n")
    if observed.status is not VerificationStatus.VERIFIED:
        raise ValueError(f"Provider listener ownership is unverified: {observed.reason}")


def run_case(case: PilotCase, destination: Path, seeds: tuple[int, ...]) -> dict[str, Any]:
    destination.mkdir()
    source, build = destination / "source", destination / "build"
    original = InputSnapshot.capture(case.source)
    checkout = checkout_provenance(case.source)
    shutil.copytree(case.source, source, ignore=shutil.ignore_patterns(*SNAPSHOT_IGNORED))
    overlay = InputSnapshot.capture(case.overlay) if case.overlay else None
    overlay_checkout = checkout_provenance(case.overlay) if case.overlay else None
    if case.overlay:
        shutil.copytree(
            case.overlay,
            source,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*SNAPSHOT_IGNORED),
        )
    materialized = InputSnapshot.capture(source)
    identity = materialized.fingerprint
    shutil.copytree(source, build)
    artifacts: dict[str, str] | None = None

    def verify_inputs() -> None:
        original.verify(case.source)
        if checkout_provenance(case.source) != checkout:
            raise ValueError("Pilot source checkout changed during observation")
        if case.overlay and overlay:
            overlay.verify(case.overlay)
            if checkout_provenance(case.overlay) != overlay_checkout:
                raise ValueError("Pilot overlay checkout changed during observation")
        if source_identity(source) != identity:
            raise ValueError("Pilot source changed during observation")
        materialized.verify(build, allow_outputs=True)
        if artifacts is not None and _artifacts(build) != artifacts:
            raise ValueError("Pilot built artifacts changed during observation")

    java = tool_command("javaparser")[0]
    maven = shutil.which("mvn") or str(ROOT / ".tools/apache-maven-3.9.11/bin/mvn")
    environment = {
        k: v
        for k, v in os.environ.items()
        if k not in {"JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "MAVEN_OPTS"}
    }
    environment["JAVA_HOME"] = str(Path(java).parent.parent)

    def command(args: tuple[str, ...]) -> list[str]:
        return [java if args[0] == "java" else maven if args[0] == "mvn" else args[0], *args[1:]]

    selected_port = urlsplit(case.url).port
    provider = command(case.provider)
    if case.framework == "spring":
        provider += [
            "--server.address=127.0.0.1",
            f"--server.port={selected_port}",
            "--spring.profiles.active=default",
        ]
    else:
        provider[1:1] = [
            "-Dquarkus.http.host=127.0.0.1",
            f"-Dquarkus.http.port={selected_port}",
            "-Dquarkus.profile=prod",
        ]
    static = asyncio.run(static_observation(case, source, destination))
    if static["source_fingerprint"] != identity:
        raise ValueError("Static and runtime source identities disagree")
    verify_inputs()
    build_started = time.perf_counter()
    try:
        built = subprocess.run(
            command(case.build), cwd=build, env=environment, capture_output=True, timeout=600
        )
        (destination / "build.log").write_bytes(built.stdout + built.stderr)
    except subprocess.TimeoutExpired as exc:
        (destination / "build.log").write_bytes((exc.stdout or b"") + (exc.stderr or b""))
        raise
    finally:
        verify_inputs()
    if built.returncode:
        raise ValueError("Fixture build failed; see build.log")
    artifacts = _artifacts(build)
    if not artifacts:
        raise ValueError("Fixture build produced no checked artifacts")
    (destination / "deployment.json").write_text(
        json.dumps(
            {
                "source_fingerprint": identity,
                "schema_version": 2,
                "checkout_revision": checkout.revision,
                "checkout_dirty": checkout.dirty,
                "checkout": asdict(checkout),
                "original_fingerprint": original.fingerprint,
                "overlay_fingerprint": overlay.fingerprint if overlay else None,
                "overlay_checkout": asdict(overlay_checkout) if overlay_checkout else None,
                "build_input_fingerprint": materialized.fingerprint,
                "build_elapsed_seconds": time.perf_counter() - build_started,
                "artifacts": artifacts,
                "provider_command": provider,
                "consumer_command": command(case.consumer),
                "java": subprocess.check_output(
                    [java, "-version"], stderr=subprocess.STDOUT, text=True
                ),
                "maven": subprocess.check_output([maven, "--version"], env=environment, text=True),
            },
            indent=2,
        )
        + "\n"
    )
    rows = []
    parsed = urlsplit(case.url)
    assert parsed.hostname is not None and parsed.port is not None
    hostname, port_number = parsed.hostname, parsed.port
    for seed in seeds:
        verify_inputs()
        run = destination / str(seed)
        run.mkdir()
        with socket.socket() as port:
            if port.connect_ex((parsed.hostname, parsed.port)) == 0:
                raise ValueError(
                    "Pilot port is already occupied; no existing service was contacted"
                )
        with (run / "startup.log").open("wb") as log:
            process = subprocess.Popen(
                provider,
                cwd=build,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            started = time.time()

            try:
                ready = time.monotonic() + 120
                while True:
                    if process.poll() is not None or time.monotonic() >= ready:
                        raise ValueError("Provider failed to become ready; see startup.log")
                    with socket.socket() as probe:
                        if probe.connect_ex((parsed.hostname, parsed.port)) == 0:
                            break
                    time.sleep(0.1)
                _verify_listener(process, hostname, port_number, run)
                (run / "process.json").write_text(
                    json.dumps(
                        {
                            "pid": process.pid,
                            "process_group": os.getpgid(process.pid),
                            "started_at_unix": started,
                            "command": provider,
                            "source_fingerprint": identity,
                            "deployment": "../deployment.json",
                        },
                        indent=2,
                    )
                    + "\n"
                )
                witness = _http(case)
                (run / "http.json").write_text(json.dumps(witness, indent=2) + "\n")
                _verify_listener(process, hostname, port_number, run)
                consumer = subprocess.run(
                    command(case.consumer),
                    cwd=build,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                (run / "consumer.log").write_text(consumer.stdout + consumer.stderr)
                observations = [
                    json.loads(line)
                    for line in consumer.stdout.splitlines()
                    if line.startswith('{"status"')
                ]
                if len(observations) != 1 or observations[0].get("status") is None:
                    raise ValueError("Consumer did not produce one executed HTTP observation")
                observation = observations[0]
                matched = all(
                    observation.get(k) == case.expected[k] for k in ("status", "decoded", "value")
                )
                matched = (
                    matched
                    and consumer.returncode == case.expected["consumer_exit"]
                    and witness["status"] == case.expected["status"]
                )
                run_row = {
                    "seed": seed,
                    "observation": observation,
                    "expected_match": matched,
                    "experiment_exit": None,
                    "experiment_status": "incomplete",
                }
                (run / "result.json").write_text(json.dumps(run_row, indent=2) + "\n")
                _verify_listener(process, hostname, port_number, run)
                experiment = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "orchestrator.evaluation.runtime",
                        "--source",
                        str(source),
                        "--revision",
                        identity,
                        "--schema",
                        str(contained(source, case.oracle)),
                        "--base-url",
                        case.url,
                        "--output",
                        str(run / "contract"),
                        "--environment",
                        "isolated-java-pilot",
                        "--seed",
                        str(seed),
                        "--repetitions",
                        "1",
                        "--max-examples",
                        "50",
                        "--execute",
                    ],
                    cwd=ROOT,
                    env=environment,
                    capture_output=True,
                    timeout=600,
                )
                (run / "experiment.log").write_bytes(experiment.stdout + experiment.stderr)
                experiment_path = run / "contract/runtime.json"
                if not experiment_path.is_file():
                    raise ValueError("Generated experiment did not retain runtime evidence")
                evidence = json.loads(experiment_path.read_text())
                status = verify_experiment(
                    evidence, identity, seed, case.url, experiment.returncode
                )
                _verify_listener(process, hostname, port_number, run)
                run_row.update(experiment_exit=experiment.returncode, experiment_status=status)
                (run / "result.json").write_text(json.dumps(run_row, indent=2) + "\n")
                rows.append(run_row)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
                (run / "stopped.json").write_text(
                    json.dumps({"exit_code": process.returncode, "stopped_at_unix": time.time()})
                    + "\n"
                )
                admissibility = Verification(
                    VerificationStatus.UNAVAILABLE, "Input verification did not complete."
                )
                try:
                    verify_inputs()
                    admissibility = Verification(VerificationStatus.VERIFIED)
                except (OSError, ValueError) as exc:
                    admissibility = Verification(VerificationStatus.MISMATCH, str(exc))
                    for previous_seed in seeds:
                        previous = destination / str(previous_seed) / "result.json"
                        if previous.is_file():
                            row = json.loads(previous.read_text())
                            row["observed_expected_match"] = row["expected_match"]
                            row.update(
                                status="incomplete",
                                expected_match=False,
                                admissibility=asdict(admissibility),
                            )
                            previous.write_text(json.dumps(row, indent=2) + "\n")
                    raise
                finally:
                    (run / "admissibility.json").write_text(
                        json.dumps(asdict(admissibility), indent=2) + "\n"
                    )
    return {
        "id": case.name,
        "status": "complete",
        "source_fingerprint": identity,
        "expected": case.expected,
        "static": static,
        "admissibility": asdict(Verification(VerificationStatus.VERIFIED)),
        "runs": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest", type=Path, default=ROOT / "tests/fixtures/runtime/manifest.json"
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--case", action="append")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    cases, seeds = load_cases(args.manifest.resolve())
    if args.case:
        if not set(args.case).issubset(c.name for c in cases):
            parser.error("Unknown pilot case")
        cases = tuple(c for c in cases if c.name in args.case)
    output = args.output.resolve()
    if output.is_relative_to(args.manifest.parent.resolve()):
        parser.error("Pilot output must be outside fixture sources")
    if not args.execute:
        print(
            json.dumps(
                {"execution_requested": False, "cases": [c.name for c in cases], "seeds": seeds}
            )
        )
        return 0

    def cancel(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt("Runtime pilot cancelled")

    signal.signal(signal.SIGTERM, cancel)
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    suites = ET.Element("testsuites")
    for case in cases:
        try:
            row = run_case(case, contained(output, case.name), seeds)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            partial = [
                json.loads(path.read_text())
                for seed in seeds
                if (path := output / case.name / str(seed) / "result.json").is_file()
            ]
            row = {"id": case.name, "status": "incomplete", "reason": str(exc), "runs": partial}
        rows.append(row)
        suite = ET.SubElement(suites, "testsuite", name=case.name)
        if row["status"] == "incomplete":
            ET.SubElement(
                ET.SubElement(suite, "testcase", name="collection"), "error", message=row["reason"]
            )
        for run in row["runs"]:
            test = ET.SubElement(suite, "testcase", name=str(run["seed"]))
            if not run["expected_match"]:
                ET.SubElement(
                    test, "failure", message="Observation disagrees with frozen expectation"
                )
        suite.set("tests", str(len(suite)))
        suite.set("errors", str(sum(t.find("error") is not None for t in suite)))
        suite.set("failures", str(sum(t.find("failure") is not None for t in suite)))
        (output / "pilot.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "platform": platform.platform(),
                    "hardware": {
                        "machine": platform.machine(),
                        "processor": platform.processor(),
                        "cpu_count": os.cpu_count(),
                    },
                    "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
                    "scope": "Controlled fixtures; not representative application accuracy or energy measurements.",
                    "expected_cases": [case.name for case in cases],
                    "collection_complete": len(rows) == len(cases)
                    and all(row["status"] == "complete" for row in rows),
                    "cases": rows,
                },
                indent=2,
            )
            + "\n"
        )
        ET.ElementTree(suites).write(output / "junit.xml", encoding="unicode")
        print(case.name, row["status"], flush=True)
    return int(
        any(
            r["status"] != "complete" or not all(run["expected_match"] for run in r["runs"])
            for r in rows
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
