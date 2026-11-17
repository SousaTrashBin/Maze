"""Tooling absence applies to applications; unknown roles cannot become clean negatives."""

import unittest
from dataclasses import replace

from orchestrator.core.application import MavenModule
from orchestrator.core.discovery.inventory import BuildModule, ModuleRole
from orchestrator.core.discovery.maven import MavenDependency
from orchestrator.logical_analysis.contracts.openapi_tooling import OpenApiSchemaValidator
from tests.support.models import application_model


class OpenApiToolingApplicabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_application_library_aggregator_and_unknown_roles(self):
        module = MavenModule(
            "web/pom.xml",
            "example",
            "web",
            "jar",
            (MavenDependency("org.springframework.boot", "spring-boot-starter-web"),),
            (),
        )
        for role in ModuleRole:
            with self.subTest(role=role):
                model = application_model(
                    modules=(module,),
                    application_inventory=(BuildModule("web", "maven", role),),
                )
                result = await OpenApiSchemaValidator().validate(model)
                if role in {ModuleRole.LIBRARY, ModuleRole.AGGREGATOR}:
                    self.assertFalse(result.violations)
                    self.assertTrue(result.notes)
                else:
                    self.assertEqual(len(result.warnings), 1)
                    self.assertEqual(
                        result.warnings[0].presentation.identity, (module.path, "example", "web")
                    )
                self.assertEqual(bool(result.coverage), role is ModuleRole.UNKNOWN)
        unknown = await OpenApiSchemaValidator().validate(application_model(modules=(module,)))
        self.assertEqual(len(unknown.warnings), 1)
        self.assertTrue(unknown.coverage)
        declared = replace(
            module,
            dependencies=(
                *module.dependencies,
                MavenDependency("org.springdoc", "springdoc-openapi-ui"),
            ),
        )
        result = await OpenApiSchemaValidator().validate(application_model(modules=(declared,)))
        self.assertFalse(result.violations)
        self.assertFalse(result.coverage)

    async def test_local_parent_tooling_is_inherited_and_changes_are_not_cached_across_runs(self):
        import tempfile
        from pathlib import Path

        from orchestrator.core.analysis.cache import ExtractionCache
        from orchestrator.core.discovery.maven import projects

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "app").mkdir()
            (root / "app/pom.xml").write_text(
                "<project><parent><groupId>example</groupId><artifactId>parent</artifactId>"
                "<version>1</version></parent><artifactId>app</artifactId></project>"
            )
            for tooling in (True, False):
                dependency = (
                    "<dependency><groupId>org.springdoc</groupId>"
                    "<artifactId>springdoc-openapi-ui</artifactId></dependency>"
                    if tooling
                    else ""
                )
                (root / "pom.xml").write_text(
                    "<project><groupId>example</groupId><artifactId>parent</artifactId>"
                    "<version>1</version><packaging>pom</packaging><dependencies>"
                    "<dependency><groupId>org.springframework.boot</groupId>"
                    "<artifactId>spring-boot-starter-web</artifactId></dependency>"
                    f"{dependency}</dependencies></project>"
                )
                modules = tuple(
                    MavenModule(
                        path.relative_to(root).as_posix(),
                        project.group_id,
                        project.artifact_id,
                        project.packaging,
                        project.dependencies,
                        project.plugins,
                    )
                    for path, project in projects(root, cache=ExtractionCache(root))
                )
                result = await OpenApiSchemaValidator().validate(
                    application_model(
                        modules=modules,
                        application_inventory=(
                            BuildModule("app", "maven", ModuleRole.APPLICATION),
                        ),
                    )
                )
                self.assertEqual(len(result.warnings), 0 if tooling else 1)
                self.assertFalse(result.coverage)
