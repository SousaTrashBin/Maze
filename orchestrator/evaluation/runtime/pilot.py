"""Run the controlled Java fixture pilot separately from static validation."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from orchestrator.core.source import contained, source_identity
from orchestrator.core.tooling.toolchain import ROOT, tool_command


@dataclass(frozen=True)
class PilotCase:
    name: str
    source: Path
    overlay: Path | None
    url: str
    oracle: str
    request: dict[str, Any]
    expected: dict[str, Any]
    build: tuple[str, ...]
    provider: tuple[str, ...]
    consumer: tuple[str, ...]


def load_cases(manifest: Path) -> tuple[tuple[PilotCase, ...], tuple[int, ...]]:
    value = json.loads(manifest.read_text())
    if value.get("schema_version") != 1 or value.get("seeds") != [42, 43, 44]:
        raise ValueError("Pilot requires schema 1 and the predeclared seed schedule")
    cases = []
    names = set()
    for row in value["cases"]:
        name, url = row["id"], urlsplit(row["base_url"])
        if (
            name in names
            or not name
            or url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or not url.port
        ):
            raise ValueError("Pilot requires unique cases and loopback-only HTTP URLs")
        names.add(name)
        source = contained(manifest.parent, row["source"])
        overlay = contained(manifest.parent, row["overlay"]) if row["overlay"] else None
        if not source.is_dir() or overlay is not None and not overlay.is_dir():
            raise ValueError("Pilot source and overlay must exist")
        commands = [tuple(row[k]) for k in ("build", "provider", "consumer")]
        if any(not c or not all(isinstance(a, str) and a for a in c) for c in commands):
            raise ValueError("Pilot commands must be nonempty argument lists")
        cases.append(
            PilotCase(
                name,
                source,
                overlay,
                row["base_url"],
                row["oracle"],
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


def run_case(case: PilotCase, destination: Path, seeds: tuple[int, ...]) -> dict[str, Any]:
    destination.mkdir()
    source, build = destination / "source", destination / "build"
    shutil.copytree(case.source, source)
    if case.overlay:
        shutil.copytree(case.overlay, source, dirs_exist_ok=True)
    identity = source_identity(source)
    shutil.copytree(source, build)
    java = tool_command("javaparser")[0]
    maven = shutil.which("mvn") or str(ROOT / ".tools/apache-maven-3.9.11/bin/mvn")
    environment = os.environ | {"JAVA_HOME": str(Path(java).parent.parent)}

    def command(args: tuple[str, ...]) -> list[str]:
        return [java if args[0] == "java" else maven if args[0] == "mvn" else args[0], *args[1:]]

    built = subprocess.run(
        command(case.build), cwd=build, env=environment, capture_output=True, timeout=600
    )
    (destination / "build.log").write_bytes(built.stdout + built.stderr)
    if built.returncode:
        raise ValueError("Fixture build failed; see build.log")
    artifacts = _artifacts(build)
    if not artifacts:
        raise ValueError("Fixture build produced no checked artifacts")
    (destination / "deployment.json").write_text(
        json.dumps(
            {
                "source_fingerprint": identity,
                "artifacts": artifacts,
                "provider_command": command(case.provider),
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
    for seed in seeds:
        run = destination / str(seed)
        run.mkdir()
        with socket.socket() as port:
            if port.connect_ex((parsed.hostname, parsed.port)) == 0:
                raise ValueError(
                    "Pilot port is already occupied; no existing service was contacted"
                )
        with (run / "startup.log").open("wb") as log:
            process = subprocess.Popen(
                command(case.provider),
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
                (run / "process.json").write_text(
                    json.dumps(
                        {
                            "pid": process.pid,
                            "process_group": process.pid,
                            "started_at_unix": started,
                            "command": command(case.provider),
                            "source_fingerprint": identity,
                            "deployment": "../deployment.json",
                        },
                        indent=2,
                    )
                    + "\n"
                )
                witness = _http(case)
                (run / "http.json").write_text(json.dumps(witness, indent=2) + "\n")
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
                if any(r["status"] == "incomplete" for r in evidence["runs"]):
                    raise ValueError("Generated experiment is incomplete")
                rows.append(
                    {
                        "seed": seed,
                        "observation": observation,
                        "expected_match": matched,
                        "experiment_exit": experiment.returncode,
                    }
                )
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=10)
                (run / "stopped.json").write_text(
                    json.dumps({"exit_code": process.returncode, "stopped_at_unix": time.time()})
                    + "\n"
                )
    if source_identity(source) != identity or _artifacts(build) != artifacts:
        raise ValueError("Pilot source or built artifacts changed during observation")
    return {
        "id": case.name,
        "status": "complete",
        "source_fingerprint": identity,
        "expected": case.expected,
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
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    suites = ET.Element("testsuites")
    for case in cases:
        try:
            row = run_case(case, output / case.name, seeds)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            row = {"id": case.name, "status": "incomplete", "reason": str(exc)}
        rows.append(row)
        suite = ET.SubElement(suites, "testsuite", name=case.name)
        if row["status"] == "incomplete":
            ET.SubElement(
                ET.SubElement(suite, "testcase", name="collection"), "error", message=row["reason"]
            )
        else:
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
                    "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
                    "scope": "Controlled fixtures; not representative application accuracy or energy measurements.",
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
