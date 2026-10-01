import os
import xmltodict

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
                rel_path = os.path.relpath(root_dir, target_dir)
                rel_parts = rel_path.split(os.sep)
                service_name = rel_parts[0] if len(rel_parts) == 1 else os.path.basename(root_dir)

                try:
                    with open(pom_path, "r", encoding="utf-8") as f:
                        pom = xmltodict.parse(f.read())
                    
                    project = pom.get("project", {})
                    
                    is_web_service = False
                    has_openapi = False

                    dependencies_block = project.get("dependencies") or {}
                    deps = dependencies_block.get("dependency", [])
                    if isinstance(deps, dict):
                        deps = [deps]
                        
                    for dep in deps:
                        if not isinstance(dep, dict):
                            continue
                        artifact_id = dep.get("artifactId", "")
                        if not artifact_id:
                            continue
                        
                        scope = dep.get("scope", "")
                        
                        if scope != "test":
                            if any(web_dep in artifact_id for web_dep in ["spring-boot-starter-web", "quarkus-resteasy", "quarkus-resteasy-reactive", "quarkus-rest"]) and "client" not in artifact_id:
                                is_web_service = True
                            elif any(api_dep in artifact_id for api_dep in ["springdoc-openapi", "springfox", "quarkus-smallrye-openapi", "quarkus-resteasy-reactive"]):
                                has_openapi = True

                    build_block = project.get("build") or {}
                    plugins_block = build_block.get("plugins") or {}
                    plugins = plugins_block.get("plugin", [])
                    if isinstance(plugins, dict):
                        plugins = [plugins]
                        
                    for plugin in plugins:
                        if not isinstance(plugin, dict):
                            continue
                        artifact_id = plugin.get("artifactId", "").lower()
                        if "openapi" in artifact_id or "swagger" in artifact_id:
                            has_openapi = True

                    if is_web_service and not has_openapi:
                        violations.append(
                            {
                                "severity": "WARNING",
                                "file": "pom.xml",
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
