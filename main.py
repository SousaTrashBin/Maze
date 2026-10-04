import argparse
import asyncio
import os
import sys

from orchestrator.core.models import ValidationResult

from orchestrator.logical_analysis.contract_analysis.api_versioning import (
    ApiVersioningValidator,
)
from orchestrator.logical_analysis.contract_analysis.crudy_service import (
    CrudyServiceValidator,
)
from orchestrator.logical_analysis.contract_analysis.grpc_schema import (
    GrpcSchemaValidator,
)
from orchestrator.logical_analysis.contract_analysis.json_schema import (
    JsonSchemaValidator,
)
from orchestrator.logical_analysis.contract_analysis.openapi_schema import (
    OpenApiSchemaValidator,
)
from orchestrator.logical_analysis.graph_analysis.cyclic_dependency import (
    CyclicDependencyValidator,
)
from orchestrator.logical_analysis.graph_analysis.hublike_dependency import (
    HublikeDependencyValidator,
)
from orchestrator.logical_analysis.graph_analysis.message_chains import (
    MessageChainsValidator,
)
from orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infra_analysis.shared_libraries import (
    SharedLibrariesValidator,
)
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)


class Colors:
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


async def main():
    parser = argparse.ArgumentParser(description="Zero-Joule CI/CD Orchestrator")
    parser.add_argument(
        "--target", "-t", required=True, help="Target directory to scan"
    )
    parser.add_argument(
        "--infra",
        "-i",
        action="store_true",
        help="Run Infrastructure Analysis validators",
    )
    parser.add_argument(
        "--contract", "-c", action="store_true", help="Run Contract Analysis validators"
    )
    parser.add_argument(
        "--graph", "-g", action="store_true", help="Run Graph Analysis validators"
    )
    parser.add_argument("--all", "-a", action="store_true", help="Run all validators")
    parser.add_argument(
        "--no-color", action="store_true", help="Disable colored output"
    )
    parser.add_argument(
        "--baseline", "-b", help="Path to the baseline directory containing previous OpenAPI specs for contract diffing"
    )
    parser.add_argument(
        "--generate-openapi", action="store_true", help="Attempt to automatically run Maven to generate OpenAPI specs"
    )
    args = parser.parse_args()

    if args.no_color or not sys.stdout.isatty():
        if not os.environ.get("GITHUB_ACTIONS") and not os.environ.get("GITLAB_CI"):
            Colors.RED = Colors.GREEN = Colors.YELLOW = Colors.BLUE = Colors.BOLD = (
                Colors.RESET
            ) = ""

    target_repository = os.path.abspath(args.target)

    if not os.path.exists(target_repository):
        print(
            f"{Colors.RED}Target directory not found: {target_repository}{Colors.RESET}",
            file=sys.stderr,
        )
        sys.exit(1)

    validators = []

    if args.infra or args.all:
        validators.append(HardcodedEndpointsValidator())
        validators.append(SharedPersistencyValidator())
        validators.append(SharedLibrariesValidator())

    if args.contract or args.all:
        validators.append(ApiVersioningValidator())
        validators.append(OpenApiSchemaValidator())
        validators.append(GrpcSchemaValidator())
        validators.append(JsonSchemaValidator())
        validators.append(CrudyServiceValidator())
        
        from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
        validators.append(OpenApiDiffValidator(baseline_dir=args.baseline, generate_specs=args.generate_openapi))

    if args.graph or args.all:
        validators.append(CyclicDependencyValidator())
        validators.append(MessageChainsValidator())
        validators.append(HublikeDependencyValidator())

    if not validators:
        print(
            f"{Colors.YELLOW}No validators selected. Use --infra, --contract, --graph, or --all.{Colors.RESET}",
            file=sys.stderr,
        )
        sys.exit(1)

    print(
        f"{Colors.BOLD}{Colors.BLUE}Scanning target:{Colors.RESET} {target_repository}"
    )
    tasks = [validator.validate(target_repository) for validator in validators]
    results = await asyncio.gather(*tasks)

    print(f"\n{Colors.BOLD}Validation Report:{Colors.RESET}")
    print("-" * 50)

    total_errors = 0
    total_warnings = 0

    for result in results:
        if isinstance(result, ValidationResult):
            result = result.to_dict()
        validator_name = result["validator_name"]
        violations = result["violations"]

        errors = [v for v in violations if v.get("severity") == "ERROR"]
        warnings = [v for v in violations if v.get("severity") == "WARNING"]

        total_errors += len(errors)
        total_warnings += len(warnings)

        if not violations:
            print(f"{Colors.GREEN}[PASSED]{Colors.RESET} {validator_name}")
            continue

        status_label = (
            f"{Colors.RED}[FAILED]{Colors.RESET}"
            if errors
            else f"{Colors.YELLOW}[WARNINGS]{Colors.RESET}"
        )
        print(f"{status_label} {validator_name}")

        for v in errors:
            filename = os.path.basename(v["file"])
            print(
                f"  {Colors.RED}[ERROR]{Colors.RESET} {filename}:{v['line_number']} - {v['issue']}"
            )
            print(f"          > {v['line_content']}")

        for v in warnings:
            filename = os.path.basename(v["file"])
            print(
                f"  {Colors.YELLOW}[WARN]{Colors.RESET}  {filename}:{v['line_number']} - {v['issue']}"
            )
            print(f"          > {v['line_content']}")

        print("-" * 50)

    print(
        f"{Colors.BOLD}Summary: {Colors.RED}{total_errors} error(s){Colors.RESET}{Colors.BOLD}, {Colors.YELLOW}{total_warnings} warning(s){Colors.RESET}{Colors.BOLD}.{Colors.RESET}"
    )

    if total_errors > 0:
        print(
            f"{Colors.BOLD}{Colors.RED}CI/CD Pipeline Failed:{Colors.RESET} Critical issues detected."
        )
        sys.exit(1)
    else:
        print(f"{Colors.BOLD}{Colors.GREEN}CI/CD Pipeline Passed.{Colors.RESET}")
        sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())
