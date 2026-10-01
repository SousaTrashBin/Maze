import os
import xml.etree.ElementTree as ET

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class OpenApiSchemaValidator(ContractAnalysisValidator):
    """Detects if web API microservices lack an OpenAPI specification generator."""

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Schema Validator"

    @property
    def description(self) -> str:
        return "Ensures that all web-facing microservices self-document their REST contracts via OpenAPI/Swagger."

    def _strip_ns(self, tag: str) -> str:
        """Strips XML namespaces from element tags."""
        return tag.split("}")[-1] if "}" in tag else tag

    async def validate(self, target_dir: str) -> dict:
        violations = []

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

                    is_web_service = False
                    has_openapi = False

                    for elem in root:
                        if self._strip_ns(elem.tag) == "dependencies":
                            for dep in elem:
                                if self._strip_ns(dep.tag) == "dependency":
                                    dep_artifact_id = None
                                    dep_scope = None
                                    for child in dep:
                                        child_tag = self._strip_ns(child.tag)
                                        if child_tag == "artifactId":
                                            dep_artifact_id = child.text
                                        elif child_tag == "scope":
                                            dep_scope = child.text

                                    if dep_artifact_id and dep_scope != "test":
                                        if (
                                            "spring-boot-starter-web" in dep_artifact_id
                                            or "quarkus-resteasy" in dep_artifact_id
                                            and "client" not in dep_artifact_id
                                            or "quarkus-rest" in dep_artifact_id
                                            and "client" not in dep_artifact_id
                                        ):
                                            is_web_service = True
                                        elif (
                                            "springdoc-openapi" in dep_artifact_id
                                            or "springfox" in dep_artifact_id
                                            or "quarkus-smallrye-openapi"
                                            in dep_artifact_id
                                        ):
                                            has_openapi = True

                    for elem in root.iter():
                        if self._strip_ns(elem.tag) == "plugin":
                            plugin_artifact_id = None
                            for child in elem:
                                if self._strip_ns(child.tag) == "artifactId":
                                    plugin_artifact_id = child.text
                            if plugin_artifact_id and plugin_artifact_id.strip():
                                if (
                                    "openapi" in plugin_artifact_id.lower()
                                    or "swagger" in plugin_artifact_id.lower()
                                ):
                                    has_openapi = True

                    if is_web_service and not has_openapi:
                        violations.append(
                            {
                                "severity": "WARNING",
                                "file": "pom.xml / build.gradle",
                                "line_number": 0,
                                "line_content": f"Service: {service_name}",
                                "issue": f"Undocumented Contract Smell: '{service_name}' exposes HTTP APIs but does not include OpenAPI/Swagger generation. API Schema is missing.",
                            }
                        )

                except Exception:
                    continue

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
