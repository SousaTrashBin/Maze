"""Docker declarations provide bounded facts without building or running images."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.dockerfile import read_dockerfile


class DockerfileTests(unittest.TestCase):
    def test_quarkus_directory_copy_and_json_copy_preserve_module_ownership(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "api").mkdir()
            (root / "api/pom.xml").write_text("<project/>")
            (root / "Dockerfile").write_text(
                'FROM java\nCOPY ["api/target/quarkus-app/", "/deployments/"]\n'
                'WORKDIR /deployments\nENTRYPOINT ["java", "-jar", "quarkus-run.jar"]\n'
            )
            (root / "compose.yaml").write_text("services: {api: {build: .}}")
            self.assertEqual(read_compose(root).services[0].root, "api")

    def test_copy_inputs_cannot_escape_through_symlinks(self):
        with TemporaryDirectory() as temporary, TemporaryDirectory() as external:
            root = Path(temporary)
            (root / "api").symlink_to(external, target_is_directory=True)
            path = root / "Dockerfile"
            path.write_text("FROM java\nCOPY api/target/app.jar /app.jar\n")
            with self.assertRaisesRegex(ValueError, "escapes|symbolic"):
                read_dockerfile(root, path)

    def test_env_overrides_build_arguments_and_escaped_references_stay_unknown(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Dockerfile"
            path.write_text(
                "FROM java\nARG PROFILE=default\nENV PROFILE=runtime\n"
                "ENV SELECTED=$PROFILE ESCAPED=\\$PROFILE\n"
            )
            facts = read_dockerfile(root, path, build_args={"PROFILE": "supplied"})
            self.assertIsNone(dict(facts.environment)["ESCAPED"])
            path.write_text(path.read_text().replace(" ESCAPED=\\$PROFILE", ""))
            self.assertEqual(
                dict(read_dockerfile(root, path, build_args={"PROFILE": "supplied"}).environment)[
                    "SELECTED"
                ],
                "runtime",
            )

    def test_unresolved_copy_cannot_reuse_known_artifact_ownership(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "api").mkdir()
            (root / "api/pom.xml").write_text("<project/>")
            (root / "Dockerfile").write_text(
                "FROM java\nCOPY api/target/api.jar /app.jar\nCOPY $UNKNOWN /app.jar\n"
                'ENTRYPOINT ["java", "-jar", "/app.jar"]\n'
            )
            (root / "compose.yaml").write_text("services: {http: {build: .}}")
            service = read_compose(root).services[0]
            self.assertNotEqual(service.root, "api")
            self.assertIn("artifact_ownership_unknown", service.deployment_limits)

    def test_new_entrypoint_resets_inherited_command_and_exec_never_expands_args(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Dockerfile"
            path.write_text(
                'FROM java AS base\nCMD ["-Dspring.profiles.active=prod", "Main"]\n'
                'FROM base\nENTRYPOINT ["java", "Main"]\n'
            )
            self.assertFalse(read_dockerfile(root, path).limits)
            path.write_text('FROM java\nARG APP=app\nENTRYPOINT ["java", "-jar", "/$APP.jar"]\n')
            self.assertIn("dockerfile_startup", read_dockerfile(root, path).limits)

    def test_root_context_artifact_copy_identifies_application(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "api").mkdir()
            (root / "api/pom.xml").write_text("<project><artifactId>api</artifactId></project>")
            (root / "Dockerfile").write_text(
                "FROM java\nARG APP=api\nCOPY ${APP}/target/*.jar /app/\n"
                'ENTRYPOINT ["java", "-jar", "/app/api.jar"]\n'
            )
            (root / "compose.yaml").write_text("services: {http: {build: .}}")
            service = read_compose(root).services[0]
            self.assertEqual(service.root, "api")
            self.assertEqual(service.ownership_origin, "dockerfile_artifact_copy")
            self.assertIn("api/pom.xml", service.inputs)

    def test_stage_copy_lineage_and_launch_override_select_artifact(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for module in ("api", "worker"):
                (root / module).mkdir()
                (root / module / "build.gradle").write_text("plugins { id 'java' }")
            (root / "Dockerfile").write_text(
                "FROM gradle AS builder\nWORKDIR /workspace\nCOPY . .\nRUN ./gradlew build\n"
                "FROM java\nCOPY --from=builder /workspace/api/build/libs/api.jar /api.jar\n"
                "COPY --from=builder /workspace/worker/build/libs/worker.jar /worker.jar\n"
                'ENTRYPOINT ["java"]\nCMD ["-jar", "/api.jar"]\n'
            )
            compose = root / "compose.yaml"
            compose.write_text('services: {http: {build: ., command: ["-jar", "/worker.jar"]}}')
            self.assertEqual(read_compose(root).services[0].root, "worker")
            self.assertFalse((root / "api/build").exists())

    def test_conflicting_artifact_copies_do_not_pick_an_owner(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for module in ("api", "worker"):
                (root / module).mkdir()
                (root / module / "pom.xml").write_text("<project/>")
            (root / "Dockerfile").write_text(
                "FROM java\nCOPY api/target/a.jar /app.jar\nCOPY worker/target/b.jar /app.jar\n"
                'ENTRYPOINT ["java", "-jar", "/app.jar"]\n'
            )
            (root / "compose.yaml").write_text("services: {http: {build: .}}")
            service = read_compose(root).services[0]
            self.assertIsNone(service.root)
            self.assertIn("artifact_ownership_ambiguous", service.deployment_limits)

    def test_build_arguments_are_scoped_and_env_uses_previous_instruction(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Dockerfile"
            path.write_text(
                "ARG PROFILE=global\nFROM java AS base\nARG PROFILE\n"
                "ENV SELECTED=$PROFILE BEFORE=old\n"
                "ENV BEFORE=new SNAPSHOT=$BEFORE\nFROM base AS child\n"
                "WORKDIR /srv/${PROFILE}\n"
            )
            facts = read_dockerfile(root, path, build_args={"PROFILE": "docker"})
            self.assertEqual(dict(facts.environment)["SELECTED"], "docker")
            self.assertEqual(dict(facts.environment)["SNAPSHOT"], "old")
            self.assertNotIn("PROFILE", dict(facts.environment))
            self.assertEqual(facts.working_directory, "/srv/docker")
            path.write_text("ARG PROFILE=global\nFROM java\nENV SELECTED=$PROFILE\n")
            self.assertIsNone(dict(read_dockerfile(root, path).environment)["SELECTED"])

    def test_compose_build_args_and_override_merge(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text(
                "FROM java\nARG PROFILE=default\nARG PREFIX=/default\n"
                "ENV SPRING_PROFILES_ACTIVE=$PROFILE SERVER_SERVLET_CONTEXT_PATH=$PREFIX\n"
            )
            (root / "compose.yaml").write_text(
                "services: {api: {build: {context: ., args: {PROFILE: docker, PREFIX: /edge}}}}"
            )
            (root / "compose.override.yaml").write_text(
                "services: {api: {build: {args: {PROFILE: prod}}}}"
            )
            env = dict(read_compose(root).services[0].environment)
            self.assertEqual(env["SPRING_PROFILES_ACTIVE"], "prod")
            self.assertEqual(env["SERVER_SERVLET_CONTEXT_PATH"], "/edge")
            (root / "compose.override.yaml").write_text(
                "services: {api: {build: {args: [PROFILE]}}}"
            )
            self.assertIn(
                "SPRING_PROFILES_ACTIVE", read_compose(root).services[0].unresolved_environment
            )

    def test_combined_java_entrypoint_and_cmd_and_launch_replacement(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text(
                'FROM java\nENTRYPOINT ["java"]\nCMD ["-jar", "/app.jar"]\n'
            )
            self.assertNotIn(
                "dockerfile_startup", read_dockerfile(root, root / "Dockerfile").limits
            )
            compose = root / "compose.yaml"
            compose.write_text('services: {api: {build: ., command: ["-jar", "/other.jar"]}}')
            self.assertFalse(read_compose(root).services[0].configuration_limits)
            compose.write_text('services: {api: {build: ., entrypoint: ["java", "Main"]}}')
            self.assertFalse(read_compose(root).services[0].configuration_limits)
            compose.write_text('services: {api: {build: ., entrypoint: ["sh", "launch.sh"]}}')
            self.assertIn("dockerfile_startup", read_compose(root).services[0].configuration_limits)

    def test_heredoc_and_system_properties_do_not_supply_clean_startup_facts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            dockerfile = root / "Dockerfile"
            dockerfile.write_text(
                'FROM java\nENV\tSPRING_PROFILES_ACTIVE=docker\nENTRYPOINT ["java", "-Dspring.profiles.active=prod", "Main"]\n'
            )
            self.assertIn("dockerfile_startup", read_dockerfile(root, dockerfile).limits)
            dockerfile.write_text("FROM java\nRUN <<EOF\nENV SPRING_PROFILES_ACTIVE=fake\nEOF\n")
            facts = read_dockerfile(root, dockerfile)
            self.assertFalse(facts.environment)
            self.assertIn("dockerfile_heredoc", facts.limits)

    def test_selected_build_stage_does_not_use_final_stage_defaults(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text(
                "FROM java AS builder\nFROM java\nENV SPRING_PROFILES_ACTIVE=wrong\n"
            )
            (root / "compose.yaml").write_text(
                "services: {api: {build: {context: ., target: builder}}}"
            )
            service = read_compose(root).services[0]
            self.assertFalse(service.environment)
            self.assertIn("dockerfile_selection", service.configuration_limits)

    def test_final_stage_environment_and_stage_inheritance(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            dockerfile = root / "Dockerfile"
            dockerfile.write_text(
                'FROM java AS builder\nENV SPRING_PROFILES_ACTIVE=builder\nFROM java AS runtime\nENV SPRING_PROFILES_ACTIVE=docker OTHER=literal\nRUN touch must-not-exist\nENTRYPOINT ["java", "Main"]\n'
            )
            facts = read_dockerfile(root, dockerfile)
            self.assertEqual(dict(facts.environment)["SPRING_PROFILES_ACTIVE"], "docker")
            self.assertFalse(facts.limits)
            self.assertFalse((root / "must-not-exist").exists())
            dockerfile.write_text(
                "FROM java AS base\nENV PROFILE=base\nFROM base\nENV OTHER=value\n"
            )
            self.assertEqual(dict(read_dockerfile(root, dockerfile).environment)["PROFILE"], "base")

    def test_compose_overrides_image_defaults_including_unknown_overrides(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text(
                'FROM java\nENV SPRING_PROFILES_ACTIVE=docker\nENTRYPOINT ["java", "Main"]\n'
            )
            compose = root / "compose.yaml"
            compose.write_text("services: {api: {build: .}}")
            service = read_compose(root).services[0]
            self.assertEqual(dict(service.environment)["SPRING_PROFILES_ACTIVE"], "docker")
            self.assertIn("Dockerfile", service.inputs)
            compose.write_text(
                'services: {api: {build: ., environment: {SPRING_PROFILES_ACTIVE: "${UNKNOWN}"}}}'
            )
            service = read_compose(root).services[0]
            self.assertNotIn("SPRING_PROFILES_ACTIVE", dict(service.environment))
            self.assertIn("SPRING_PROFILES_ACTIVE", service.unresolved_environment)

    def test_unknown_environment_and_startup_overrides_remain_explicit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            dockerfile = root / "Dockerfile"
            dockerfile.write_text(
                'FROM java\nARG PROFILE\nENV SPRING_PROFILES_ACTIVE=${PROFILE}\nENTRYPOINT ["sh", "launch.sh"]\n'
            )
            facts = read_dockerfile(root, dockerfile)
            self.assertIsNone(dict(facts.environment)["SPRING_PROFILES_ACTIVE"])
            self.assertTrue(facts.limits)

    def test_one_arg_instruction_can_declare_multiple_names(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Dockerfile"
            path.write_text("FROM scratch\nARG FOO BAR\nENV FIRST=${FOO} SECOND=${BAR}\n")
            facts = read_dockerfile(root, path, build_args={"FOO": "first", "BAR": "second"})
            self.assertEqual(dict(facts.environment), {"FIRST": "first", "SECOND": "second"})
            path.write_text("FROM scratch\nARG FOO=1 BAR=2\nENV FIRST=${FOO} SECOND=${BAR}\n")
            facts = read_dockerfile(root, path)
            self.assertEqual(dict(facts.environment), {"FIRST": "1", "SECOND": "2"})
