import asyncio
import json
import os
import shutil
import sys

from orchestrator.logical_analysis.infra_analysis.base_infra import (
    InfraAnalysisValidator,
)


class HardcodedEndpointsValidator(InfraAnalysisValidator):
    """Detects hardcoded IP addresses and ports using Semgrep."""

    @property
    def specificity_name(self) -> str:
        return "Hardcoded Endpoints"

    @property
    def description(self) -> str:
        return "Scans files for hardcoded IP addresses or localhost references using Semgrep AST."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "infra-rules.yml")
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
                print(f"Error parsing Semgrep output. Stderr: {stderr.decode()}")

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
