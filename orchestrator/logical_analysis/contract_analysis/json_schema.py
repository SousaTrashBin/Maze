import asyncio
import json
import os
import shutil
import sys

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class JsonSchemaValidator(ContractAnalysisValidator):
    """Detects JSON Schema validation issues on API endpoints."""

    @property
    def specificity_name(self) -> str:
        return "JSON Schema Validator"

    @property
    def description(self) -> str:
        return "Ensures that all incoming JSON payloads are structurally validated at the API boundary."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "json-schema-rules.yml")
        )

        cmd = [
            shutil.which("semgrep") or "semgrep",
            "scan",
            "--config",
            rules_path,
            "--json",
            "--quiet",
            "--exclude",
            "src/test",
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
                    rel_path = os.path.relpath(filepath, target_dir)

                    line_content = ""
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
                            "severity": "ERROR",
                            "file": rel_path,
                            "line_number": line_num,
                            "line_content": line_content,
                            "issue": "JSON Validation Smell: Endpoint accepts a JSON payload without structural validation (@Valid / @Validated / JSR-380 constraints). Risk of malformed data corruption.",
                        }
                    )
            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
