import asyncio
import json
import os
import shutil
import sys

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class CrudyServiceValidator(ContractAnalysisValidator):
    """Detects the Crudy Service smell."""

    @property
    def specificity_name(self) -> str:
        return "Crudy Service"

    @property
    def description(self) -> str:
        return "Detects Anemic Domain Models where Controllers directly manipulate Repositories without business logic layers."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "crudy-service-rules.yml")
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

                file_findings = {}
                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    check_id = issue["check_id"]

                    if filepath not in file_findings:
                        file_findings[filepath] = {"repos": [], "services": []}

                    if check_id.endswith("crudy-service-repo"):
                        file_findings[filepath]["repos"].append(issue)
                    elif check_id.endswith("crudy-service-service"):
                        file_findings[filepath]["services"].append(issue)

                for filepath, findings in file_findings.items():
                    if len(findings["repos"]) > 0 and len(findings["services"]) == 0:
                        repo_issue = findings["repos"][0]
                        line_num = repo_issue["start"]["line"]
                        rel_path = os.path.relpath(filepath, target_dir)
                        filename = os.path.basename(filepath)

                        line_content = "Class definition"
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
                                "severity": "WARNING",
                                "file": rel_path,
                                "line_number": line_num,
                                "line_content": line_content,
                                "issue": f"Crudy Service Smell: '{filename}' directly injects a Repository without a Domain/Service layer. This indicates an Anemic Domain Model acting as a simple CRUD wrapper.",
                            }
                        )
            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
