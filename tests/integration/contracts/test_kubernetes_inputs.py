"""One selected Kubernetes context supplies existing provider-generation contracts."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from orchestrator.core.discovery.config import read_config
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from tests.support.environment import tool_environment


class KubernetesPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_quarkus_yaml_ordinal_reaches_real_generation_without_private_properties(self):

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary)
            source = root / "source"
            java = source / "src/main/java"
            java.mkdir(parents=True)
            (java / "Api.java").write_text(
                'import jakarta.ws.rs.Path; import jakarta.ws.rs.GET; @Path("/items") class Api { @GET String items() { return ""; } }'
            )
            (source / "pom.xml").write_text(
                "<project><artifactId>api</artifactId><dependencies><dependency><groupId>io.quarkus</groupId><artifactId>quarkus-rest</artifactId></dependency><dependency><groupId>io.quarkus</groupId><artifactId>quarkus-config-yaml</artifactId></dependency></dependencies><build><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>docker</executable><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>example/api</argument><argument>.</argument></arguments></configuration></plugin></plugins></build></project>"
            )
            (source / "Dockerfile").write_text(
                'FROM java\nENV QUARKUS_PROFILE=prod\nENTRYPOINT ["java", "Main"]\n'
            )
            (source / "app.yaml").write_text(
                yaml.safe_dump_all(
                    [
                        {
                            "apiVersion": "v1",
                            "kind": "Secret",
                            "metadata": {"name": "settings"},
                            "stringData": {
                                "application.yaml": "config_ordinal: 310\nquarkus.http.root-path: /yaml\nprivate.key: private-yaml-value\n"
                            },
                        },
                        {
                            "apiVersion": "v1",
                            "kind": "Pod",
                            "metadata": {"name": "api"},
                            "spec": {
                                "volumes": [
                                    {"name": "settings", "secret": {"secretName": "settings"}}
                                ],
                                "containers": [
                                    {
                                        "name": "api",
                                        "image": "example/api",
                                        "env": [
                                            {
                                                "name": "QUARKUS_CONFIG_LOCATIONS",
                                                "value": "file:/settings/application.yaml",
                                            },
                                            {
                                                "name": "QUARKUS_HTTP_ROOT_PATH",
                                                "value": "/environment",
                                            },
                                        ],
                                        "volumeMounts": [
                                            {"name": "settings", "mountPath": "/settings"}
                                        ],
                                    }
                                ],
                            },
                        },
                    ]
                )
            )
            model = await build_application_model(source)
            self.assertTrue(model.generated_contracts, model.provider_failure)
            self.assertEqual(model.generated_contracts[0].context_path, "/yaml")
            self.assertFalse(list(source.rglob("*.class")))

    async def test_unmounted_source_configuration_and_framework_default_profile_are_retained(self):
        import shutil

        from tests.support.paths import FIXTURES

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            shutil.copytree(FIXTURES / "preparation/maven/spring", source)
            pom = source / "api/pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "</project>",
                    "<build><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>docker</executable><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>example/api</argument><argument>.</argument></arguments></configuration></plugin></plugins></build></project>",
                )
            )
            (source / "api/Dockerfile").write_text('FROM java\nENTRYPOINT ["java", "Main"]\n')
            (source / "app.yaml").write_text(
                "apiVersion: v1\nkind: Pod\nmetadata: {name: api}\nspec: {containers: [{name: api, image: example/api}]}\n"
            )
            model = await build_application_model(source)
            self.assertTrue(model.generated_contracts, model.provider_failure)
            self.assertEqual(model.generated_contracts[0].context_path, "/api")
            self.assertFalse(list(source.rglob("*.class")))

    async def test_selected_kubernetes_mount_prefix_reaches_source_contract(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            source = root / "source"
            java = source / "src/main/java"
            java.mkdir(parents=True)
            (java / "Api.java").write_text(
                '@org.springframework.web.bind.annotation.RestController class Api { @org.springframework.web.bind.annotation.GetMapping("/items") String items() { return ""; } }'
            )
            (java / "Peer.java").write_text(
                'import org.springframework.cloud.openfeign.FeignClient; import org.springframework.web.bind.annotation.GetMapping; @FeignClient(name="peer", url="http://api.example.test/API") interface Peer { @GetMapping("/items") String items(); }'
            )
            (source / "pom.xml").write_text(
                """<project><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.4.1</version><relativePath/></parent><artifactId>api</artifactId><build><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>docker</executable><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>example/api</argument><argument>.</argument></arguments></configuration></plugin></plugins></build></project>"""
            )
            (source / "Dockerfile").write_text('FROM java\nENTRYPOINT ["java", "Main"]\n')
            (source / "app.yaml").write_text(
                yaml.safe_dump_all(
                    [
                        {
                            "apiVersion": "v1",
                            "kind": "ConfigMap",
                            "metadata": {"name": "config"},
                            "data": {
                                "application.properties": "server.servlet.context-path=/mounted\nprivate.key=private-config-value\n"
                            },
                        },
                        {
                            "apiVersion": "v1",
                            "kind": "Pod",
                            "metadata": {"name": "api", "labels": {"app": "api"}},
                            "spec": {
                                "volumes": [{"name": "config", "configMap": {"name": "config"}}],
                                "containers": [
                                    {
                                        "name": "api",
                                        "image": "example/api",
                                        "ports": [{"containerPort": 8080}],
                                        "env": [
                                            {"name": "SPRING_PROFILES_ACTIVE", "value": "docker"},
                                            {
                                                "name": "SPRING_CONFIG_LOCATION",
                                                "value": "file:/config/application.properties",
                                            },
                                        ],
                                        "volumeMounts": [
                                            {"name": "config", "mountPath": "/config"}
                                        ],
                                    }
                                ],
                            },
                        },
                        {
                            "apiVersion": "v1",
                            "kind": "Service",
                            "metadata": {"name": "api"},
                            "spec": {
                                "selector": {"app": "api"},
                                "ports": [{"port": 80, "targetPort": 8080}],
                            },
                        },
                        {
                            "apiVersion": "networking.k8s.io/v1",
                            "kind": "IngressClass",
                            "metadata": {"name": "local-nginx"},
                            "spec": {"controller": "k8s.io/ingress-nginx"},
                        },
                        {
                            "apiVersion": "networking.k8s.io/v1",
                            "kind": "Ingress",
                            "metadata": {
                                "name": "api",
                                "annotations": {
                                    "nginx.ingress.kubernetes.io/use-regex": "true",
                                    "nginx.ingress.kubernetes.io/rewrite-target": "/mounted/$2",
                                },
                            },
                            "spec": {
                                "ingressClassName": "local-nginx",
                                "rules": [
                                    {
                                        "host": "api.example.test",
                                        "http": {
                                            "paths": [
                                                {
                                                    "path": "/api(/|$)(.*)",
                                                    "pathType": "ImplementationSpecific",
                                                    "backend": {
                                                        "service": {
                                                            "name": "api",
                                                            "port": {"number": 80},
                                                        }
                                                    },
                                                }
                                            ]
                                        },
                                    }
                                ],
                            },
                        },
                    ],
                    sort_keys=False,
                )
            )
            observed = []

            def configuration(directory, *, cache=None):
                values = read_config(directory, cache=cache)
                self.assertIsNotNone(cache.configurations)
                key = (directory.relative_to(cache.target).as_posix(), cache.deployment_context)
                self.assertEqual(cache.configurations[key], values)
                observed.append((cache.deployment_context, dict(values)))
                return values

            with patch("orchestrator.pipeline.ingestion.read_config", side_effect=configuration):
                model = await build_application_model(source)
            self.assertTrue(model.generated_contracts, model.provider_failure)
            self.assertEqual(model.generated_contracts[0].context_path, "/mounted")
            self.assertFalse(list(source.rglob("*.class")))
            self.assertEqual(len(observed), 1)
            final_context, values = observed[0]
            self.assertEqual(final_context.services, model.deployment.services)
            self.assertEqual(final_context.routes, model.deployment.routes)
            self.assertEqual(model.configuration["."], values)
            expected = (await analyze(model, Pillar.LOGICAL)).to_dict()
            shutil.rmtree(source)
            with (
                patch(
                    "orchestrator.core.discovery.config.read_config",
                    side_effect=AssertionError("Model-only analysis"),
                ),
                patch.dict(
                    os.environ,
                    {"SERVER_SERVLET_CONTEXT_PATH": "/host", "SPRING_PROFILES_ACTIVE": "host"},
                ),
            ):
                report = await analyze(model, Pillar.LOGICAL)
            self.assertEqual(report.to_dict(), expected)
            self.assertNotIn("private-config-value", str(report.to_dict()))
            self.assertEqual(model.configuration["."], values)
