"""GitHub adapter for the portable pipeline; bootstrap/publication use only stdlib."""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Invocation:
    repository: str
    source_revision: str
    baseline_revision: str
    arguments: list[str]

    @classmethod
    def load(cls, directory: Path) -> "Invocation":
        value = json.loads((directory / "invocation.json").read_text())
        if (
            not isinstance(value, dict)
            or not all(
                isinstance(value.get(k), str)
                for k in ("repository", "source_revision", "baseline_revision")
            )
            or not isinstance(value.get("arguments"), list)
            or not all(isinstance(v, str) for v in value["arguments"])
            or not SHA.fullmatch(value["source_revision"])
            or value["baseline_revision"]
            and not SHA.fullmatch(value["baseline_revision"])
        ):
            raise ValueError("Invalid invocation metadata")
        return cls(
            value["repository"],
            value["source_revision"],
            value["baseline_revision"],
            value["arguments"],
        )


def git(repository: Path, *arguments: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-C",
            str(repository),
            *arguments,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        # Do not echo authenticated Git configuration or remote diagnostics.
        raise ValueError(f"Git {arguments[0]} failed (exit {result.returncode})")
    return result.stdout.strip()


def checkout_baseline(revision: str, destination: Path, url: str, token: str) -> None:
    repository = destination.with_suffix(".git")
    repository.mkdir()
    git(repository, "init", "--bare", "-q")
    environment = {
        k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "MAZE_TOKEN"
    }
    environment["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        authorization = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        environment.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"http.{url}.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {authorization}",
            }
        )
    git(
        repository,
        "fetch",
        "--no-tags",
        "--no-recurse-submodules",
        "--depth=1",
        url,
        revision,
        env=environment,
    )
    git(repository, "worktree", "add", "--detach", str(destination), revision, env=environment)


def boolean(name: str, default: str = "false") -> bool:
    value = os.environ.get(f"MAZE_{name}", default)
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


def checkout_identity(target: Path) -> tuple[Path, str]:
    repository = Path(git(target, "rev-parse", "--show-toplevel")).resolve()
    revision = git(repository, "rev-parse", "HEAD")
    if not SHA.fullmatch(revision):
        raise ValueError("Cannot identify the checked-out revision")
    if git(repository, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "HEAD", "--"):
        raise ValueError(
            "Application checkout has tracked modifications; commit or restore them first"
        )
    return repository, revision


def prepare(directory: Path) -> None:
    boolean("CACHE", "true")
    workspace = Path(os.environ["GITHUB_WORKSPACE"])
    target = (workspace / os.environ.get("MAZE_TARGET", ".")).resolve()
    repository, revision = checkout_identity(target)
    if directory.is_relative_to(repository):
        raise ValueError("Invocation outputs must be outside the application checkout")
    sample = os.environ.get("MAZE_SAMPLE", "application")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", sample):
        raise ValueError(
            "sample must use lowercase letters, digits and hyphens, starting with a letter or digit"
        )
    arguments = [
        "run",
        "--target",
        str(target),
        "--output",
        str(directory / "reports"),
        "--sample",
        sample,
        "--revision",
        revision,
        "--no-color",
    ]
    for name, choices, default in (
        ("extraction-mode", {"research", "native"}, "research"),
        ("contract-source", {"auto", "declared", "generated"}, "auto"),
    ):
        value = os.environ.get("MAZE_" + name.upper().replace("-", "_"), default)
        if value not in choices:
            raise ValueError(f"Invalid {name}: expected one of {sorted(choices)}")
        arguments.extend([f"--{name}", value])
    for name, default, minimum in (("chain-length", "4", 2), ("hub-degree", "5", 1)):
        value = os.environ.get("MAZE_" + name.upper().replace("-", "_"), default)
        if not value.isascii() or not value.isdecimal() or int(value) < minimum:
            raise ValueError(f"{name} must be an integer of at least {minimum}")
        arguments.extend([f"--{name}", value])
    for name in ("include-supporting-checks", "require-complete-coverage"):
        if boolean(name.upper().replace("-", "_")):
            arguments.append(f"--{name}")
    for name in ("deployment-context", "java-dependencies", "generate-openapi"):
        value = os.environ.get("MAZE_" + name.upper().replace("-", "_"), "")
        if value:
            path = (target / value).resolve()
            if not path.is_relative_to(target):
                raise ValueError(f"{name} must be inside the target")
            if not path.is_file():
                raise ValueError(f"{name} does not name an existing file")
            arguments.extend([f"--{name}", str(path)])
    baseline = os.environ.get("MAZE_BASELINE_REF", "")
    baseline_path = os.environ.get("MAZE_BASELINE_PATH", "")
    if baseline and baseline_path:
        raise ValueError("baseline-ref and baseline-path are mutually exclusive")
    if baseline == "pr-base":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        request = event.get("pull_request") if isinstance(event, dict) else None
        base = request.get("base") if isinstance(request, dict) else None
        baseline = base.get("sha", "") if isinstance(base, dict) else ""
        if not baseline:
            raise ValueError("pr-base requires a pull-request event")
    if baseline and not SHA.fullmatch(baseline):
        raise ValueError("baseline-ref must be pr-base or a full lowercase commit SHA")
    invocation = Invocation(str(repository), revision, baseline, arguments)
    (directory / "invocation.json").write_text(json.dumps(asdict(invocation)))
    if baseline_path:
        existing = (workspace / baseline_path).resolve()
        baseline_root, baseline_revision = checkout_identity(existing)
        if directory.is_relative_to(baseline_root):
            raise ValueError("Invocation outputs must be outside the baseline checkout")
        arguments.extend(["--baseline", str(existing)])
        invocation = Invocation(str(repository), revision, baseline_revision, arguments)
        (directory / "invocation.json").write_text(json.dumps(asdict(invocation)))
    elif baseline:
        name = os.environ["GITHUB_REPOSITORY"]
        if os.environ.get(
            "GITHUB_SERVER_URL", "https://github.com"
        ) != "https://github.com" or not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
            raise ValueError("Baseline fetching supports the workflow repository on github.com")
        checkout_baseline(
            baseline,
            directory / "baseline",
            f"https://github.com/{name}.git",
            os.environ.get("MAZE_TOKEN", ""),
        )
        baseline_target = directory / "baseline" / target.relative_to(repository)
        if not baseline_target.is_dir():
            raise ValueError("Requested baseline does not contain the target directory")
        arguments.extend(["--baseline", str(baseline_target)])
        (directory / "invocation.json").write_text(json.dumps(asdict(invocation)))
    baseline_generation = os.environ.get("MAZE_BASELINE_GENERATE_OPENAPI", "")
    if baseline_generation:
        if "--baseline" not in arguments:
            raise ValueError("baseline-generate-openapi requires baseline sources")
        root = Path(arguments[arguments.index("--baseline") + 1])
        selected = (root / baseline_generation).resolve()
        if not selected.is_relative_to(root) or not selected.is_file():
            raise ValueError("baseline-generate-openapi must name a contained baseline file")
        arguments.extend(["--baseline-generate-openapi", str(selected)])
        (directory / "invocation.json").write_text(json.dumps(asdict(invocation)))
    if os.environ.get("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
            stream.write(
                "toolchain-key="
                + hashlib.sha256((ROOT / "toolchain.lock.json").read_bytes()).hexdigest()
                + "\n"
            )


@dataclass(frozen=True)
class ActionResult:
    analysis_complete: bool = False
    coverage_complete: bool = False
    gate_allowed: bool = False


def run(directory: Path) -> int:
    from orchestrator.core.analysis.settings import LogicalAnalysisSettings
    from orchestrator.core.results import LogicalScope
    from orchestrator.pipeline.cli import parser
    from orchestrator.pipeline.policy import DecisionPolicy

    invocation = Invocation.load(directory)
    with (directory / "reports/analysis.log").open("w") as stream:
        process = subprocess.run(
            [sys.executable, "-m", "orchestrator.pipeline", *invocation.arguments],
            cwd=ROOT,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env={k: v for k, v in os.environ.items() if k not in {"MAZE_TOKEN", "PYTHONPATH"}},
        )
    args = parser().parse_args(invocation.arguments)
    unified = json.loads((directory / "reports/decision/unified.json").read_text())
    if (
        not isinstance(unified, dict)
        or unified.get("schema_version") != 1
        or not isinstance(unified.get("reports"), list)
    ):
        raise ValueError("Missing or malformed pipeline decision")
    settings = LogicalAnalysisSettings(
        args.chain_length,
        args.hub_degree,
        LogicalScope.CORE_AND_SUPPORTING_CHECKS
        if args.include_supporting_checks
        else LogicalScope.MICROSERVICE_CORE,
    )
    decision = DecisionPolicy(
        require_complete_coverage=args.require_complete_coverage, expected_settings=settings
    ).evaluate(unified["reports"], {args.sample: invocation.source_revision})
    if unified.get("decision") != decision.to_dict() or process.returncode != int(
        not decision.allowed
    ):
        raise ValueError("Pipeline exit status and recorded decision disagree")
    logical = None
    for report in unified["reports"]:
        if not isinstance(report, dict):
            raise ValueError("Malformed pillar report")
        pillar = report.get("pillar")
        if pillar not in {"logical", "security", "energy"}:
            raise ValueError("Unexpected pillar")
        if json.loads((directory / f"reports/{pillar}/report.json").read_text()) != report:
            raise ValueError("Pillar artifact differs from the gate evidence")
        if pillar == "logical":
            logical = report
    if logical is None:
        raise ValueError("Logical report missing")
    if any(
        not (directory / f"reports/{section}/summary.md").is_file()
        for section in ("decision", "logical", "security", "energy")
    ):
        raise ValueError("Required report summary missing")
    result = ActionResult(
        logical["status"] in {"PASSED", "FAILED"}, logical["coverage_complete"], decision.allowed
    )
    (directory / "result.json").write_text(json.dumps(asdict(result)))
    return process.returncode


def publish(directory: Path) -> None:
    result = ActionResult()
    if (directory / "result.json").is_file():
        value = json.loads((directory / "result.json").read_text())
        if (
            not isinstance(value, dict)
            or set(value) != set(asdict(result))
            or not all(type(v) is bool for v in value.values())
        ):
            raise ValueError("Invalid action result")
        result = ActionResult(**value)
    invocation = Invocation.load(directory) if (directory / "invocation.json").is_file() else None
    outcomes = os.environ.get("MAZE_STEP_OUTCOMES", "")
    summary = "# MAZE CI integration\n\n" + (
        "Pipeline results follow.\n\n"
        if (directory / "result.json").is_file()
        else "**Integration failed; an accepting analysis was not produced.**\n\n"
    )
    summary += f"Stage outcomes: `{outcomes}`.\n\n"
    if invocation:
        summary += f"Analyzed commit: `{invocation.source_revision}`.\n\n"
        summary += f"Baseline commit: `{invocation.baseline_revision or 'not selected'}`.\n\n"
    for section in ("decision", "logical", "security", "energy"):
        path = directory / f"reports/{section}/summary.md"
        summary += (
            path.read_text() + "\n\n" if path.is_file() else f"## {section}: report unavailable\n\n"
        )
    summary += f"Full reports and diagnostics: artifact `{directory.name}`.\n"
    (directory / "reports/integration-summary.md").write_text(summary)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
        stream.write(summary)
    outputs = {
        "reports-path": str(directory / "reports"),
        "artifact-name": directory.name,
        "source-revision": invocation.source_revision if invocation else "",
        "baseline-revision": invocation.baseline_revision if invocation else "",
        **{key.replace("_", "-"): str(value).lower() for key, value in asdict(result).items()},
    }
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        for key, value in outputs.items():
            if "\n" in value or "\r" in value:
                raise ValueError("Invalid output value")
            stream.write(f"{key}={value}\n")
    if invocation and (directory / "baseline.git").is_dir() and (directory / "baseline").exists():
        git(
            directory / "baseline.git",
            "worktree",
            "remove",
            "--force",
            str(directory / "baseline"),
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "run", "publish"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory.resolve()
    try:
        if args.phase == "prepare":
            prepare(directory)
        elif args.phase == "run":
            return run(directory)
        else:
            publish(directory)
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        message = f"MAZE {args.phase} failed: {exc}\n"
        with (directory / "reports/integration-errors.txt").open("a") as stream:
            stream.write(message)
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
