import asyncio
import json
import os
import shutil
import sys

import yaml

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class ApiVersioningValidator(ContractAnalysisValidator):
    """Detects missing API versioning."""

    @property
    def specificity_name(self) -> str:
        return "No API Versioning"

    @property
    def description(self) -> str:
        return "Scans REST controllers to ensure endpoints follow semantic versioning practices."

    async def validate(self, target_dir: str) -> dict:
        import re

        violations = []

        global_config_files = [
            "application.properties",
            "application.yml",
            "application.yaml",
            "bootstrap.yml",
            "bootstrap.yaml",
        ]
        global_versioned = False

        properties_to_check = [
            "server.servlet.context-path",
            "spring.mvc.servlet.path",
            "spring.webflux.base-path",
            "quarkus.http.root-path",
            "quarkus.resteasy.path",
            "quarkus.resteasy-reactive.path",
        ]

        for root, dirs, files in os.walk(target_dir):
            for file in files:
                if file in global_config_files:
                    try:
                        with open(os.path.join(root, file), "r", encoding="utf-8") as f:
                            content = f.read()
                            if file.endswith(".properties"):
                                for prop in properties_to_check:
                                    if re.search(
                                        rf"{re.escape(prop)}\s*[:=]\s*.*?/v[0-9]+",
                                        content,
                                    ):
                                        global_versioned = True
                                        break

                            if file.endswith((".yml", ".yaml")):
                                def flatten(d, prefix=""):
                                    for k, v in (d.items() if isinstance(d, dict) else []):
                                        full_key = f"{prefix}.{k}" if prefix else k
                                        if isinstance(v, dict):
                                            yield from flatten(v, full_key)
                                        elif v is not None:
                                            yield full_key, str(v)

                                try:
                                    data = yaml.safe_load(content)
                                    for key, val in flatten(data):
                                        if key in properties_to_check and re.search(r"/v[0-9]+", val):
                                            global_versioned = True
                                            break
                                except yaml.YAMLError:
                                    pass
                    except Exception:
                        pass
                if global_versioned:
                    break
            if global_versioned:
                break

        if global_versioned:
            return {
                "validator_name": self.name,
                "violations_count": 0,
                "violations": [],
            }

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "contract-rules.yml")
        )

        cmd = [
            shutil.which("semgrep") or "semgrep",
            "scan",
            "--config",
            rules_path,
            "--json",
            "--quiet",
            target_dir,
        ]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            print(f"[WARN] semgrep exited with code {process.returncode}", file=sys.stderr)

        if stdout:
            try:
                semgrep_results = json.loads(stdout)
                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    line_num = issue["start"]["line"]

                    line_content = "Code snippet unavailable"
                    try:
                        with open(filepath, "r", encoding="utf-8") as f:
                            for i, line in enumerate(f, start=1):
                                if i == line_num:
                                    line_content = line.strip()
                                    break
                    except Exception:
                        pass

                    violations.append(
                        {
                            "severity": issue["extra"]["severity"],
                            "file": filepath,
                            "line_number": line_num,
                            "line_content": line_content,
                            "issue": issue["extra"]["message"],
                        }
                    )
            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
