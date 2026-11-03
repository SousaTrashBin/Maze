"""Static Maven image recipes include generated contexts without claiming their bytes."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.image_recipes import image_recipes


class MavenImageRecipeTests(unittest.TestCase):
    def fixture(self, root: Path, *, build: str = "", extra: str = "--load") -> None:
        (root / "docker").mkdir()
        (root / "docker/Dockerfile").write_text(
            "FROM java AS builder\nARG ARTIFACT_NAME\n"
            "COPY ${ARTIFACT_NAME}.jar application.jar\n"
            "RUN java -Djarmode=layertools -jar application.jar extract\n"
            "FROM java\nCOPY --from=builder dependencies/ ./\n"
            'ENTRYPOINT ["java", "org.springframework.boot.loader.launch.JarLauncher"]\n'
        )
        (root / "pom.xml").write_text(
            "<project><groupId>example</groupId><artifactId>parent</artifactId>"
            "<packaging>pom</packaging><version>1</version>"
            "<properties><container.platform>linux/amd64</container.platform>"
            f"<container.build.extraarg>{extra}</container.build.extraarg></properties>"
            + build
            + "<profiles><profile><id>buildDocker</id><build><pluginManagement><plugins>"
            "<plugin><artifactId>exec-maven-plugin</artifactId><executions><execution>"
            "<configuration><executable>docker</executable>"
            "<workingDirectory>${basedir}/../docker</workingDirectory><arguments>"
            "<argument>build</argument><argument>-f</argument><argument>Dockerfile</argument>"
            "<argument>--build-arg</argument>"
            "<argument>ARTIFACT_NAME=${project.build.finalName}</argument>"
            "<argument>--platform</argument><argument>${container.platform}</argument>"
            "<argument>${container.build.extraarg}</argument><argument>-t</argument>"
            "<argument>registry/${project.artifactId}</argument>"
            "<argument>${project.build.directory}</argument></arguments></configuration>"
            "</execution></executions></plugin></plugins></pluginManagement></build>"
            "</profile></profiles></project>"
        )
        for name in ("api", "worker"):
            (root / name).mkdir()
            (root / name / "pom.xml").write_text(
                "<project><parent><groupId>example</groupId><artifactId>parent</artifactId>"
                f"<version>1</version></parent><artifactId>{name}</artifactId></project>"
            )
        (root / "compose.yaml").write_text("services: {http: {image: registry/api}}")

    def test_original_recipe_uses_default_build_properties_without_artifacts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            recipes = {recipe.root: recipe for recipe in image_recipes(root)}
            self.assertEqual(set(recipes), {"api", "worker"})
            api = recipes["api"]
            self.assertEqual(api.build_context, "api/target")
            self.assertEqual(dict(api.build_args), {"ARTIFACT_NAME": "api-1"})
            self.assertEqual(api.inputs, ("api/pom.xml", "pom.xml"))
            self.assertFalse((root / "api/target").exists())
            service = read_compose(root).services[0]
            self.assertEqual(service.root, "api")
            self.assertIn("docker/Dockerfile", service.inputs)
            self.assertFalse(any("target" in path for path in service.inputs))

    def test_inherited_build_fields_are_rebased_and_child_fields_override(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root,
                build="<build><directory>${basedir}/generated</directory>"
                "<finalName>${project.artifactId}-image</finalName></build>",
            )
            child = root / "api/pom.xml"
            child.write_text(
                child.read_text().replace(
                    "</project>", "<build><finalName>custom</finalName></build></project>"
                )
            )
            recipes = {recipe.root: recipe for recipe in image_recipes(root)}
            self.assertEqual(recipes["api"].build_context, "api/generated")
            self.assertEqual(dict(recipes["api"].build_args)["ARTIFACT_NAME"], "custom")
            self.assertEqual(dict(recipes["worker"].build_args)["ARTIFACT_NAME"], "worker-image")

    def test_platform_equals_form_is_supported(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            pom = root / "pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "<argument>--platform</argument><argument>${container.platform}</argument>",
                    "<argument>--platform=${container.platform}</argument>",
                )
            )
            self.assertEqual(len(image_recipes(root)), 2)

    def test_dynamic_conflicting_and_escaping_recipes_remain_unbound(self):
        mutations = (
            ("--load", "${unresolved.extraarg}"),
            ("--load", "--load --target builder"),
            ("--load", "--target=builder"),
            ("linux/amd64", "${env.PLATFORM}"),
            ("ARTIFACT_NAME=${project.build.finalName}", "ARTIFACT_NAME=${dynamic.name}"),
            ("<argument>${project.build.directory}</argument>", "<argument>missing</argument>"),
            (
                "<argument>${project.build.directory}</argument>",
                "<argument>${basedir}/../../outside</argument>",
            ),
            (
                "<argument>${project.build.directory}</argument>",
                "<argument>--build-arg=ARTIFACT_NAME=other</argument>"
                "<argument>${project.build.directory}</argument>",
            ),
            (
                "<argument>${project.build.directory}</argument>",
                "<argument>--platform=linux/arm64</argument>"
                "<argument>${project.build.directory}</argument>",
            ),
            (
                "</profile></profiles>",
                "</profile><profile><id>alternate</id><build>"
                "<directory>${basedir}/alternate</directory></build></profile></profiles>",
            ),
        )
        for old, new in mutations:
            with self.subTest(replacement=new), TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.fixture(root)
                pom = root / "pom.xml"
                pom.write_text(pom.read_text().replace(old, new))
                self.assertEqual(image_recipes(root), ())
                self.assertIsNone(read_compose(root).services[0].root)

    def test_declared_build_directory_cannot_escape_or_follow_symlinks(self):
        for directory in ("${basedir}/../../outside", "${basedir}/target"):
            with self.subTest(directory=directory), TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.fixture(root, build=f"<build><directory>{directory}</directory></build>")
                if directory.endswith("target"):
                    (root / "actual").mkdir()
                    for name in ("api", "worker"):
                        (root / name / "target").symlink_to(
                            root / "actual", target_is_directory=True
                        )
                self.assertEqual(image_recipes(root), ())

    def test_conflicting_exact_image_recipes_remain_ambiguous(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            child = root / "worker/pom.xml"
            child.write_text(child.read_text().replace("<artifactId>worker", "<artifactId>api"))
            self.assertEqual(len(image_recipes(root)), 2)
            self.assertIsNone(read_compose(root).services[0].root)
