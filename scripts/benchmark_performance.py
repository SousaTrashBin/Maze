"""Measure a fixed command at several worker counts, including WSL resource evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from orchestrator.core.source import source_identity
from orchestrator.pipeline.preparation.identity import rules_fingerprint

ROOT = Path(__file__).resolve().parents[1]


def input_fingerprints() -> dict[str, str]:
    harness = hashlib.sha256()
    for path in sorted(
        [
            ROOT / "Makefile",
            ROOT / "uv.lock",
            ROOT / "pyproject.toml",
            *ROOT.joinpath("scripts").glob("*.py"),
        ]
    ):
        harness.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        harness.update(path.read_bytes())
    return {
        "rule_fingerprint": rules_fingerprint(),
        "test_fingerprint": source_identity(ROOT / "tests"),
        "harness_fingerprint": harness.hexdigest(),
    }


def proc_values(path: str) -> dict[str, int]:
    source = Path(path)
    if not source.is_file():
        return {}
    return {
        parts[0].rstrip(":"): int(parts[1])
        for line in source.read_text().splitlines()
        if len(parts := line.split()) >= 2 and parts[1].isdigit()
    }


def memory_bytes() -> int | None:
    memory = proc_values("/proc/meminfo").get("MemTotal")
    if memory is not None:
        return memory * 1024
    if sys.platform == "darwin":
        return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True))
    return None


def tree_rss(pid: int) -> int:
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True)
    processes = [tuple(map(int, row.split())) for row in rows.splitlines()]
    descendants = {pid}
    while True:
        found = {child for child, parent, _ in processes if parent in descendants}
        if found.issubset(descendants):
            break
        descendants.update(found)
    return sum(rss for child, _, rss in processes if child in descendants) * 1024


def measure(command: list[str], env: dict[str, str], log: Path) -> dict[str, Any]:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    swap_before = proc_values("/proc/vmstat")
    started = time.perf_counter()
    peak = 0
    with log.open("wb") as stream:
        child = subprocess.Popen(command, env=env, stdout=stream, stderr=stream)
        try:
            while child.poll() is None:
                peak = max(peak, tree_rss(child.pid))
                try:
                    child.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            raise
    seconds = time.perf_counter() - started
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    swap_after = proc_values("/proc/vmstat")
    cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    return {
        "seconds": seconds,
        "returncode": child.returncode,
        "cpu_seconds": cpu,
        "average_cpu_cores": cpu / seconds,
        "peak_tree_rss_bytes": peak,
        "system_swap_pages": {
            key: swap_after.get(key, 0) - swap_before.get(key, 0) for key in ("pswpin", "pswpout")
        },
        "log": str(log),
    }


def choose_worker(rows: list[dict[str, Any]]) -> int | None:
    eligible = [row for row in rows if row["successful"] and not row["swap_observed"]]
    if not eligible:
        return None
    fastest = min(row["median_seconds"] for row in eligible)
    return min(row["workers"] for row in eligible if row["median_seconds"] <= fastest * 1.05)


def evidence_signature(directory: Path, mode: str) -> str:
    root = directory / ("tests" if mode == "tests" else "output")
    evidence = {}
    for path in sorted(root.rglob("*.json")):
        document = json.loads(path.read_text())
        if mode == "tests":
            document = {
                key: value
                for key, value in document.items()
                if key not in {"seconds", "durations", "workers"}
            }
        evidence[path.relative_to(root).as_posix()] = document
    if not evidence:
        raise ValueError("Command produced no test/analysis JSON evidence for comparison")
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--mode", choices=("tests", "analysis"), default="tests")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.repeats < 1 or any(w < 1 for w in args.workers):
        parser.error("supply a command and positive worker/repeat counts")
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip())
    except subprocess.CalledProcessError:
        revision, dirty = "unknown", True
    report: dict[str, Any] = {
        "revision": revision,
        "dirty": dirty,
        "command": command,
        "mode": args.mode,
        "platform": platform.platform(),
        "cpu_count": os.process_cpu_count(),
        "memory_bytes": memory_bytes(),
        "cwd": str(Path.cwd()),
        "filesystem": subprocess.check_output(
            ["df", "-T" if sys.platform == "linux" else "-h", "."], text=True
        ),
        "meminfo": proc_values("/proc/meminfo"),
        **input_fingerprints(),
        "tool_lock_sha256": hashlib.sha256((ROOT / "toolchain.lock.json").read_bytes()).hexdigest(),
        "cgroup_limits": {
            str(path): path.read_text().strip()
            for path in (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/cpu.max"))
            if path.is_file()
        },
        "configurations": [],
    }
    (args.output / "performance.json").write_text(json.dumps(report, indent=2) + "\n")
    expected_evidence = None
    history: dict[str, bytes] = {}
    for workers in sorted(set(args.workers)):
        if workers > (os.process_cpu_count() or 1):
            continue
        runs = []
        for repeat in range(args.repeats + 1):
            directory = args.output / f"workers-{workers}-run-{repeat}"
            directory.mkdir()
            if history:
                (directory / "tests").mkdir()
                for name, contents in history.items():
                    (directory / "tests" / name).write_bytes(contents)
            env = {
                **os.environ,
                "TEST_TIMINGS_DIR": str(directory / "tests"),
                "MAZE_TIMINGS_DIR": str(directory / "analyzers"),
                "TEST_WORKERS": str(workers if args.mode == "tests" else 1),
                "MAZE_ANALYZER_WORKERS": str(workers if args.mode == "analysis" else 1),
                "MAZE_SEMGREP_JOBS": "1",
            }
            selected_command = [
                part.replace("{output}", str(directory / "output")) for part in command
            ]
            result = measure(selected_command, env, directory / "command.log")
            if result["returncode"] == 0:
                try:
                    signature = evidence_signature(directory, args.mode)
                    result["evidence_sha256"] = signature
                    if expected_evidence is None:
                        expected_evidence = signature
                    if signature != expected_evidence:
                        result["returncode"] = 1
                        result["reason"] = "Test inventory/outcomes or analysis evidence changed"
                except (ValueError, OSError) as exc:
                    result["returncode"] = 1
                    result["reason"] = f"Missing/invalid evidence: {type(exc).__name__}"
                history = {
                    path.name: path.read_bytes() for path in (directory / "tests").glob("*.json")
                }
            if any(report[key] != value for key, value in input_fingerprints().items()):
                raise RuntimeError("Analyzer or test inputs changed during performance measurement")
            result["warmup"] = repeat == 0
            (directory / "measurement.json").write_text(json.dumps(result, indent=2) + "\n")
            runs.append(result)
            print(
                f"workers={workers} run={repeat} seconds={result['seconds']:.3f} "
                f"exit={result['returncode']}",
                flush=True,
            )
            if result["returncode"] != 0:
                break
        measured = [run for run in runs if not run["warmup"]]
        row = {
            "workers": workers,
            "runs": runs,
            "successful": len(measured) == args.repeats and all(r["returncode"] == 0 for r in runs),
            "swap_observed": any(any(r["system_swap_pages"].values()) for r in runs),
            "median_seconds": statistics.median(r["seconds"] for r in measured)
            if measured
            else None,
        }
        report["configurations"].append(row)
        report["recommended_workers"] = choose_worker(report["configurations"])
        (args.output / "performance.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"Recommended workers: {report.get('recommended_workers')}; evidence: {args.output}")
    return int(
        not report["configurations"]
        or not all(row["successful"] for row in report["configurations"])
    )


if __name__ == "__main__":

    def interrupted(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
