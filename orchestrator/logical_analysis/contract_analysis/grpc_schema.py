import os
import re

from orchestrator.logical_analysis.contract_analysis.base_contract import (
    ContractAnalysisValidator,
)


class GrpcSchemaValidator(ContractAnalysisValidator):
    """Detects gRPC contract issues like legacy syntax or missing namespaces."""

    @property
    def specificity_name(self) -> str:
        return "GRPC Schema"

    @property
    def description(self) -> str:
        return "Analyzes .proto schema definitions to ensure strict contract typing and namespace isolation."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        proto_files = []
        for root_dir, dirs, files in os.walk(target_dir):
            root_normalized = os.path.abspath(root_dir).replace("\\", "/").lower()
            if any(
                ignore in root_normalized
                for ignore in ["/.git", "/.github", "/target", "/build", "/src/test"]
            ):
                continue
            for file in files:
                if file.endswith(".proto"):
                    proto_files.append(os.path.join(root_dir, file))

        for proto_path in proto_files:
            rel_path = os.path.relpath(proto_path, target_dir)

            has_syntax_proto3 = False
            has_package = False
            has_java_package = False

            try:
                with open(proto_path, "r", encoding="utf-8") as f:
                    content = f.read()

                    content_no_comments = re.sub(
                        r"/\*.*?\*/", "", content, flags=re.DOTALL
                    )
                    content_no_comments = re.sub(r"//.*", "", content_no_comments)

                    if re.search(r'syntax\s*=\s*[\'"]proto3[\'"]', content_no_comments):
                        has_syntax_proto3 = True

                    if re.search(r"package\s+[a-zA-Z0-9_\.]+\s*;", content_no_comments):
                        has_package = True

                    if re.search(
                        r'option\s+java_package\s*=\s*[\'"][a-zA-Z0-9_\.]+[\'"]\s*;',
                        content_no_comments,
                    ):
                        has_java_package = True

                if not has_syntax_proto3:
                    violations.append(
                        {
                            "severity": "ERROR",
                            "file": rel_path,
                            "line_number": 1,
                            "line_content": "Missing or legacy syntax",
                            "issue": "GRPC Contract Smell: .proto file is missing 'syntax = \"proto3\";'. Legacy proto2 contracts are prone to strictness issues.",
                        }
                    )

                if not has_package:
                    violations.append(
                        {
                            "severity": "WARNING",
                            "file": rel_path,
                            "line_number": 1,
                            "line_content": "Missing package declaration",
                            "issue": "GRPC Namespace Smell: .proto file lacks a 'package' declaration, risking contract collisions with other microservices.",
                        }
                    )

                if not has_java_package:
                    violations.append(
                        {
                            "severity": "WARNING",
                            "file": rel_path,
                            "line_number": 1,
                            "line_content": "Missing java_package option",
                            "issue": "GRPC Java Integration Smell: .proto file lacks 'option java_package', preventing robust Java code generation.",
                        }
                    )

            except Exception:
                continue

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
