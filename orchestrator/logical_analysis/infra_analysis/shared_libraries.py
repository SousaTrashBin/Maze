import os
import xmltodict
from collections import defaultdict

from orchestrator.logical_analysis.infra_analysis.base_infra import (
    InfraAnalysisValidator,
)


class SharedLibrariesValidator(InfraAnalysisValidator):
    """Detects tight coupling between microservices caused by shared internal Maven modules."""

    @property
    def specificity_name(self) -> str:
        return "Shared Libraries Analysis"

    @property
    def description(self) -> str:
        return "Parses build files to ensure microservices do not heavily couple via internal shared libraries."

    async def validate(self, target_dir: str) -> dict:
        violations = []
        root_pom = os.path.join(target_dir, "pom.xml")

        internal_group_ids = set()

        if os.path.exists(root_pom):
            try:
                with open(root_pom, "rb") as f:
                    pom = xmltodict.parse(f.read())
                ignored_prefixes = (
                    "org.springframework.boot",
                    "org.springframework.cloud",
                    "io.quarkus",
                )
                project = pom.get("project", {})
                group_id = project.get("groupId")
                if group_id:
                    group_id = group_id.strip()
                    if not group_id.startswith(ignored_prefixes):
                        internal_group_ids.add(group_id)

                if not internal_group_ids:
                    parent = project.get("parent", {})
                    parent_group_id = parent.get("groupId") if parent else None
                    if parent_group_id:
                        parent_group_id = parent_group_id.strip()
                        if not parent_group_id.startswith(ignored_prefixes):
                            internal_group_ids.add(parent_group_id)
            except Exception:
                pass

        internal_deps = defaultdict(set)

        for root_dir, dirs, files in os.walk(target_dir):
            if any(
                ignore in root_dir.lower()
                for ignore in ["/.git", "/.github", "/target", "/build"]
            ):
                continue

            if "pom.xml" in files and root_dir != target_dir:
                pom_path = os.path.join(root_dir, "pom.xml")
                service_name = os.path.relpath(root_dir, target_dir).split(os.sep)[0]

                try:
                    with open(pom_path, "rb") as f:
                        pom = xmltodict.parse(f.read())

                    project = pom.get("project", {})
                    deps = (project.get("dependencies") or {}).get("dependency")
                    if deps is not None:
                        if isinstance(deps, dict):
                            deps = [deps]
                        for dep in deps:
                            dep_group_id = dep.get("groupId")
                            dep_artifact_id = dep.get("artifactId")
                            if dep_group_id:
                                dep_group_id = dep_group_id.strip()
                            if dep_artifact_id:
                                dep_artifact_id = dep_artifact_id.strip()

                            if dep_group_id and dep_group_id in internal_group_ids:
                                internal_deps[dep_artifact_id].add(service_name)

                except Exception:
                    continue

        for library, services in internal_deps.items():
            if len(services) > 1:
                violations.append(
                    {
                        "severity": "WARNING",  # Shared utilities may be acceptable, but shared domain/core modules cause tight coupling
                        "file": "pom.xml (Multiple Services)",
                        "line_number": 0,
                        "line_content": f"Internal Library: {library}",
                        "issue": f"Shared Library Smell: The internal library '{library}' is shared by {len(services)} microservices ({', '.join(services)}), causing tight code coupling.",
                    }
                )

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
