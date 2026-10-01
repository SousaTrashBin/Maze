import asyncio
import json
import os
import re
from collections import defaultdict

from sqlalchemy.engine.url import make_url

from orchestrator.logical_analysis.infra_analysis.base_infra import (
    InfraAnalysisValidator,
)


class SharedPersistencyValidator(InfraAnalysisValidator):
    """Detects when multiple services connect to the same database."""

    DB_URL_REGEX = re.compile(
        r"(jdbc:[^\s\"\']+)|(mongodb(?:\+srv)?://[^\s\"\']+)|(postgres(?:ql)?://[^\s\"\']+)"
    )

    @property
    def specificity_name(self) -> str:
        return "Shared Persistency Analysis"

    @property
    def description(self) -> str:
        return "Extracts database URLs and ensures no two distinct microservices connect to the same schema."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "persistency-rules.yml")
        )

        cmd = [
            "/path/to/Library/Python/3.9/bin/semgrep",
            "scan",
            "--config",
            rules_path,
            "--json",
            "--quiet",
            target_dir,
        ]

        env = os.environ.copy()
        env["PATH"] = f"/path/to/Library/Python/3.9/bin:{env.get('PATH', '')}"

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        stdout, stderr = await process.communicate()

        if stdout:
            try:
                semgrep_results = json.loads(stdout)

                db_connections = defaultdict(set)

                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    line_num = issue["start"]["line"]

                    line_content = ""
                    try:
                        with open(os.path.join(target_dir, filepath), "r", encoding="utf-8") as f:
                            for i, line in enumerate(f, start=1):
                                if i == line_num:
                                    line_content = line.strip()
                                    break
                    except Exception:
                        pass

                    match = self.DB_URL_REGEX.search(line_content)
                    if not match:
                        continue

                    raw_url = match.group(0)

                    # Strip jdbc prefix to make it compatible with sqlalchemy parser
                    clean_url_str = raw_url.replace("jdbc:", "")
                    if clean_url_str.startswith("postgresql://"):
                        clean_url_str = clean_url_str.replace("postgresql://", "postgresql+psycopg2://")

                    try:
                        # Use SQLAlchemy to safely parse the URL instead of regex / string splitting
                        parsed_url = make_url(clean_url_str)
                        host = parsed_url.host or "localhost"
                        database = parsed_url.database or ""
                        
                        # Reconstruct a clean unique identifier for the database schema (ignoring query params/passwords)
                        normalized_db_id = f"{host}/{database}"
                    except Exception:
                        # Fallback for unrecognized formats
                        normalized_db_id = raw_url.split("?")[0]

                    if "$" in normalized_db_id:
                        continue

                    local_indicators = [
                        ":mem:",
                        "memory:",
                        "localhost",
                        "127.0.0.1",
                        "0.0.0.0",
                    ]
                    if any(ind in normalized_db_id.lower() for ind in local_indicators):
                        continue

                    rel_path = os.path.relpath(filepath, target_dir)
                    service_dir = rel_path.split(os.sep)[0]

                    if service_dir == rel_path or service_dir.startswith("."):
                        continue

                    IGNORE_DIRS = {
                        "config",
                        "docs",
                        "scripts",
                        "docker",
                        "k8s",
                        "deploy",
                        "kubernetes",
                        "test",
                        "tests",
                    }
                    if service_dir.lower() in IGNORE_DIRS:
                        continue
                        
                    service_dir = service_dir.replace("spring-petclinic-", "")

                    db_connections[normalized_db_id].add(service_dir)

                for db_id, services in db_connections.items():
                    if len(services) > 1:
                        violations.append(
                            {
                                "severity": "ERROR",
                                "file": "Multiple Services",
                                "line_number": 0,
                                "line_content": f"Shared by: {', '.join(services)}",
                                "issue": f"Shared Persistency Smell: The database '{db_id}' is coupled to {len(services)} different microservices.",
                            }
                        )

            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
