import asyncio
import json
import os
import subprocess
from deepdiff import DeepDiff

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class OpenApiDiffValidator(ContractAnalysisValidator):
    """Generates and compares OpenAPI specifications against a baseline to detect breaking changes."""

    def __init__(self, baseline_dir: str = None, generate_specs: bool = False):
        self.baseline_dir = baseline_dir
        self.generate_specs = generate_specs

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Contract Diff"

    @property
    def description(self) -> str:
        return "Generates OpenAPI specifications via Maven and diffs them against a baseline branch to detect breaking contract changes."

    async def _run_maven_generator(self, target_dir: str):
        for root, dirs, files in os.walk(target_dir):
            if "pom.xml" in files:
                pom_path = os.path.join(root, "pom.xml")
                
                with open(pom_path, "r", encoding="utf-8") as f:
                    content = f.read()

                # Very naive heuristic for the demo
                if "springdoc-openapi" in content:
                    cmd = ["mvn", "spring-boot:start", "springdoc-openapi:generate", "spring-boot:stop", "-f", pom_path]
                elif "quarkus" in content:
                    cmd = ["mvn", "compile", "-f", pom_path]
                else:
                    continue

                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                # We wait but ignore errors for now, best-effort generation
                await process.communicate()

    def _find_openapi_specs(self, directory: str) -> dict:
        specs = {}
        for root, dirs, files in os.walk(directory):
            if any(ignore in root.lower() for ignore in ["/.git", "/.github", "/node_modules"]):
                continue
            for file in files:
                if file.lower() in ["openapi.json", "swagger.json"]:
                    full_path = os.path.join(root, file)
                    rel_path = os.path.relpath(full_path, directory)
                    service_name = rel_path.split(os.sep)[0]
                    specs[service_name] = full_path
        return specs

    async def validate(self, target_dir: str) -> dict:
        violations = []

        if self.generate_specs:
            await self._run_maven_generator(target_dir)

        if not self.baseline_dir or not os.path.exists(self.baseline_dir):
            return {
                "validator_name": self.name,
                "violations_count": len(violations),
                "violations": violations,
            }

        target_specs = self._find_openapi_specs(target_dir)
        baseline_specs = self._find_openapi_specs(self.baseline_dir)

        for service, target_spec_path in target_specs.items():
            if service in baseline_specs:
                baseline_spec_path = baseline_specs[service]

                try:
                    with open(baseline_spec_path, "r") as fb, open(target_spec_path, "r") as ft:
                        baseline_json = json.load(fb)
                        target_json = json.load(ft)

                    # DeepDiff compares the two JSONs. We ignore additions because adding endpoints is backward-compatible.
                    # We care about deletions and type changes.
                    diff = DeepDiff(baseline_json, target_json, ignore_order=True)

                    if "dictionary_item_removed" in diff:
                        for removed in diff["dictionary_item_removed"]:
                            violations.append({
                                "severity": "ERROR",
                                "file": f"{service} OpenAPI Spec",
                                "line_number": 0,
                                "line_content": str(removed),
                                "issue": "Breaking Contract Change: An endpoint, parameter, or schema property was removed from the OpenAPI specification.",
                            })

                    if "type_changes" in diff:
                        for changed, details in diff["type_changes"].items():
                            violations.append({
                                "severity": "ERROR",
                                "file": f"{service} OpenAPI Spec",
                                "line_number": 0,
                                "line_content": f"{changed}: {details['old_type']} -> {details['new_type']}",
                                "issue": "Breaking Contract Change: The data type of a parameter or schema property was modified.",
                            })

                except Exception as e:
                    violations.append({
                        "severity": "WARNING",
                        "file": f"{service} OpenAPI Spec",
                        "line_number": 0,
                        "line_content": "",
                        "issue": f"Failed to diff OpenAPI spec: {str(e)}",
                    })

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
