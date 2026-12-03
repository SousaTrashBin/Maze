"""Thin GitHub adapter: run the public command and publish its unified report."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


class InvalidInput(ValueError):
    """A validation message built only from known input names and expected values."""


def selected_path(name: str, workspace: Path, *, required: bool = False) -> Path | None:
    value = os.environ.get(name, "")
    if not value:
        return workspace if required else None
    path = (workspace / value).resolve()
    if not path.is_relative_to(workspace):
        directory = (
            "the target directory" if name == "MAZE_DEPLOYMENT_CONTEXT" else "GITHUB_WORKSPACE"
        )
        raise InvalidInput(f"{name} must be inside {directory}.")
    return path


def arguments(directory: Path) -> list[str]:
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    target = selected_path("MAZE_TARGET", workspace, required=True)
    assert target is not None
    args = ["run", "--target", str(target), "--output", str(directory / "reports")]
    for variable, option in (
        ("MAZE_BASELINE_PATH", "--baseline"),
        ("MAZE_ENERGY_CALIBRATION", "--energy-calibration"),
        ("MAZE_DEPLOYMENT_CONTEXT", "--deployment-context"),
    ):
        selected = selected_path(
            variable, target if variable == "MAZE_DEPLOYMENT_CONTEXT" else workspace
        )
        if selected is not None:
            if variable == "MAZE_BASELINE_PATH" and not selected.is_dir():
                raise InvalidInput("MAZE_BASELINE_PATH must name an existing source directory.")
            args.extend((option, str(selected)))
    for variable, option, default, choices in (
        ("MAZE_VIEW", "--view", "overview", ("overview", "detailed", "debug")),
        ("MAZE_POLICY_MODE", "--policy-mode", "enforce", ("enforce", "report")),
    ):
        value = os.environ.get(variable, default)
        if value not in choices:
            raise InvalidInput(f"{variable} must be one of {', '.join(choices)}.")
        args.extend((option, value))
    for variable, option, default, minimum in (
        ("MAZE_CHAIN_LENGTH", "--chain-length", "4", 2),
        ("MAZE_HUB_DEGREE", "--hub-degree", "5", 1),
    ):
        value = os.environ.get(variable, default)
        try:
            valid = value.isdecimal() and int(value) >= minimum
        except ValueError:
            valid = False
        if not valid:
            raise InvalidInput(f"{variable} must be an integer of at least {minimum}.")
        args.extend((option, value))
    for variable, option in (("MAZE_REQUIRE_COMPLETE_COVERAGE", "--require-complete-coverage"),):
        value = os.environ.get(variable, "false")
        if value not in {"true", "false"}:
            raise InvalidInput(f"{variable} must be true or false.")
        if value == "true":
            args.append(option)
    args.append("--no-color")
    return args


def run(directory: Path) -> int:
    # Imported here: publish runs on the runner's system Python without MAZE's dependencies.
    from orchestrator.pipeline.reporting import require_fresh_output

    reports = directory / "reports"
    summary = reports / "summary.md"
    require_fresh_output(reports)
    options = arguments(directory)
    reports.mkdir(parents=True, exist_ok=True)
    summary.write_text("# MAZE analysis did not finish\n\nSee the workflow diagnostics.\n")
    command = [sys.executable, "-m", "orchestrator.pipeline", *options]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


def publish(directory: Path) -> int:
    reports = directory / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    summary = reports / "summary.md"
    values = {
        "reports-path": str(reports),
        "analysis-complete": "false",
        "coverage-complete": "false",
        "gate-allowed": "false",
        "source-revision": "unavailable",
    }
    summary_write_failed = False
    try:
        if any(
            not (reports / name).is_file() or (reports / name).is_symlink()
            for name in ("report.json", "report.txt", "summary.md")
        ):
            raise ValueError("Incomplete final report set")
        summary_text = summary.read_text()
        report: Any = json.loads((reports / "report.json").read_text())
        if (
            not isinstance(report, dict)
            or report.get("schema_version") != 1
            or type(report.get("analysis_complete")) is not bool
            or type(report.get("coverage_complete")) is not bool
            or not isinstance(report.get("decision"), dict)
            or type(report["decision"].get("allowed")) is not bool
            or not isinstance(report.get("reports"), list)
            or len(report["reports"]) != 3
            or not all(isinstance(row, dict) for row in report["reports"])
            or {row.get("pillar") for row in report["reports"]} != {"logical", "security", "energy"}
        ):
            raise ValueError("Invalid unified report")
        logical = next(row for row in report["reports"] if row.get("pillar") == "logical")
        revision = logical.get("source_revision")
        if isinstance(revision, str) and (
            revision == "unavailable"
            or len(revision) == 40
            and all(c in "0123456789abcdef" for c in revision)
        ):
            values["source-revision"] = revision
        values.update(
            {
                "analysis-complete": str(report["analysis_complete"]).lower(),
                "coverage-complete": str(report["coverage_complete"]).lower(),
                "gate-allowed": str(report["decision"]["allowed"]).lower(),
            }
        )
    except (OSError, ValueError, TypeError, AttributeError, StopIteration):
        summary_text = (
            "# MAZE analysis incomplete\n\nA complete valid unified report was not produced.\n"
        )
        if (
            not (reports / "report.json").exists()
            and summary.is_file()
            and not summary.is_symlink()
        ):
            try:
                previous = summary.read_text()
                if previous:
                    summary_text = previous + "\n\n" + summary_text
            except (OSError, UnicodeError):
                pass
        try:
            if summary.is_symlink():
                raise OSError("Linked report summary")
            summary.write_text(summary_text)
        except OSError:
            summary_write_failed = True
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a") as stream:
            for key, value in values.items():
                stream.write(f"{key}={value}\n")
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(step_summary).open("a") as stream:
            stream.write(summary_text)
    return int(summary_write_failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "publish"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "publish":
            return publish(args.directory.resolve())
        return run(args.directory.resolve())
    except InvalidInput as exc:
        print(f"MAZE: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError) as exc:
        print(f"MAZE integration failed ({type(exc).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
