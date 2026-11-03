"""Exact Quarkus image alternatives retain declaration provenance and uncertainty."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.quarkus_images import quarkus_images


class QuarkusImageTests(unittest.TestCase):
    def fixture(self, root: Path, extra: str = "") -> Path:
        module = root / "service"
        resources = module / "src/main/resources"
        resources.mkdir(parents=True)
        (module / "pom.xml").write_text(
            "<project><groupId>example</groupId><artifactId>api</artifactId><version>1.0</version>"
            "<dependencies><dependency><groupId>io.quarkus</groupId>"
            "<artifactId>quarkus-container-image-docker</artifactId></dependency>"
            "<dependency><groupId>io.quarkus</groupId>"
            "<artifactId>quarkus-config-yaml</artifactId></dependency></dependencies>"
            "</project>"
        )
        config = resources / "application.properties"
        config.write_text(
            "quarkus.container-image.registry=quay.io\n"
            "quarkus.container-image.group=examples\n"
            "quarkus.container-image.name=${quarkus.application.name}\n" + extra
        )
        return config

    def test_declared_components_use_maven_defaults_and_preserve_inputs(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (binding,) = quarkus_images(root)
            self.assertEqual(binding.image, "quay.io/examples/api:1.0")
            self.assertEqual(binding.root, "service")
            self.assertIsNone(binding.profile)
            self.assertEqual(
                set(binding.inputs),
                {"service/pom.xml", "service/src/main/resources/application.properties"},
            )

    def test_profile_alternatives_are_independent_and_do_not_select_prod(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root,
                "%dev.quarkus.container-image.tag=dev\n%prod.quarkus.container-image.tag=stable\n",
            )
            self.assertEqual(
                {(binding.profile, binding.image) for binding in quarkus_images(root)},
                {
                    (None, "quay.io/examples/api:1.0"),
                    ("dev", "quay.io/examples/api:dev"),
                    ("prod", "quay.io/examples/api:stable"),
                },
            )

    def test_profile_yaml_and_property_dependencies_are_literal_alternatives(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = self.fixture(
                root, "tag.suffix=release\nquarkus.container-image.tag=${tag.suffix}\n"
            )
            config.with_name("application.yaml").write_text("")
            config.with_name("application-dev.yaml").write_text("tag:\n  suffix: dev\n")
            self.assertEqual(
                {(binding.profile, binding.image) for binding in quarkus_images(root)},
                {(None, "quay.io/examples/api:release"), ("dev", "quay.io/examples/api:dev")},
            )

    def test_full_literal_image_overrides_components(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root, "quarkus.container-image.image=registry.example:5000/team/api:exact\n"
            )
            (binding,) = quarkus_images(root)
            self.assertEqual(binding.image, "registry.example:5000/team/api:exact")

    def test_duplicates_dynamics_and_imports_do_not_bind(self):
        for extra in (
            "quarkus.container-image.tag=one\nquarkus.container-image.tag=two\n",
            "quarkus.container-image.tag=${env.TAG}\n",
            "quarkus.container-image.tag=${TAG:latest}\n",
            "quarkus.container-image.name=${cycle}\ncycle=${quarkus.container-image.name}\n",
            "quarkus.config.locations=external.properties\n",
            "quarkus.container-image.registry=../../outside\n",
        ):
            with self.subTest(extra=extra), TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.fixture(root, extra)
                self.assertEqual(quarkus_images(root), ())

    def test_profile_conflict_or_import_does_not_restore_base_for_that_profile(self):
        for extra in (
            "%prod.quarkus.container-image.tag=one\n%prod.quarkus.container-image.tag=two\n",
            "%prod.quarkus.container-image.tag=stable\n%prod.quarkus.config.locations=other.properties\n",
            "%prod.quarkus.container-image.tag=stable\n%prod.quarkus.config.profile.parent=base\n",
        ):
            with self.subTest(extra=extra), TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.fixture(root, extra)
                bindings = quarkus_images(root)
                self.assertEqual(len(bindings), 1)
                self.assertIsNone(bindings[0].profile)

    def test_yaml_duplicate_keys_do_not_bind(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = self.fixture(root)
            config.with_name("application.yaml").write_text(
                "quarkus:\n  container-image:\n    tag: one\n    tag: two\n"
            )
            self.assertEqual(quarkus_images(root), ())

    def test_profile_file_requires_matching_base_file(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = self.fixture(root)
            config.with_name("application-prod.yaml").write_text(
                "quarkus:\n  container-image:\n    tag: stable\n"
            )
            (binding,) = quarkus_images(root)
            self.assertIsNone(binding.profile)

    def test_maven_profile_dependent_version_is_not_an_unconditional_default(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            pom = root / "service/pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "<version>1.0</version>",
                    "<version>${revision}</version><properties><revision>1.0</revision></properties>"
                    "<profiles><profile><id>other</id><properties>"
                    "<revision>2.0</revision></properties></profile></profiles>",
                )
            )
            self.assertEqual(quarkus_images(root), ())

    def test_cross_module_collisions_are_preserved_for_callers_to_reject(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            second = root / "other"
            second.mkdir()
            self.fixture(second)
            bindings = quarkus_images(root)
            self.assertEqual({binding.root for binding in bindings}, {"service", "other/service"})
            self.assertEqual(len({binding.image for binding in bindings}), 1)
