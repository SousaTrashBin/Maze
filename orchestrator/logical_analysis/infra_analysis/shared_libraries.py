import os
import xml.etree.ElementTree as ET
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

    def _strip_ns(self, tag: str) -> str:
        """Strips XML namespaces from tags."""
        return tag.split("}")[-1] if "}" in tag else tag

    async def validate(self, target_dir: str) -> dict:
        violations = []
        root_pom = os.path.join(target_dir, "pom.xml")

        internal_group_ids = set()

        if os.path.exists(root_pom):
            try:
                tree = ET.parse(root_pom)
                root = tree.getroot()
                ignored_prefixes = (
                    "org.springframework.boot",
                    "org.springframework.cloud",
                    "io.quarkus",
                )
                for elem in root:
                    tag = self._strip_ns(elem.tag)
                    if tag == "groupId":
                        group_id = elem.text.strip() if elem.text else None
                        if group_id and not group_id.startswith(ignored_prefixes):
                            internal_group_ids.add(group_id)

                if not internal_group_ids:
                    for elem in root:
                        tag = self._strip_ns(elem.tag)
                        if tag == "parent":
                            for child in elem:
                                if self._strip_ns(child.tag) == "groupId":
                                    group_id = (
                                        child.text.strip() if child.text else None
                                    )
                                    if group_id and not group_id.startswith(
                                        ignored_prefixes
                                    ):
                                        internal_group_ids.add(group_id)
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
                    tree = ET.parse(pom_path)
                    root = tree.getroot()

                    for elem in root:
                        if self._strip_ns(elem.tag) == "dependencies":
                            for dep in elem:
                                if self._strip_ns(dep.tag) == "dependency":
                                    dep_group_id = None
                                    dep_artifact_id = None
                                    for child in dep:
                                        child_tag = self._strip_ns(child.tag)
                                        if child_tag == "groupId":
                                            dep_group_id = (
                                                child.text.strip()
                                                if child.text
                                                else None
                                            )
                                        elif child_tag == "artifactId":
                                            dep_artifact_id = (
                                                child.text.strip()
                                                if child.text
                                                else None
                                            )

                                    if (
                                        dep_group_id
                                        and dep_group_id in internal_group_ids
                                    ):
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
