"""Image-only ownership requires exact, source-declared build recipes."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.kubernetes import read_kubernetes


class ImageBindingTests(unittest.TestCase):
    def test_mount_aliases_do_not_conflate_distinct_namespaced_resources(self):
        import yaml

        from orchestrator.core.discovery.deployment import DeploymentContext, ServiceContext
        from orchestrator.core.discovery.deployment_relationships import contextual_relationships
        from orchestrator.core.discovery.deployment_selection import deployment_selections
        from orchestrator.core.discovery.services import Service

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.fixture(root)
            services = tuple(Service(name, name) for name in ("api", "worker"))
            selections = []
            for service in services:
                path = root / service.root / "src/main/resources/application.properties"
                path.parent.mkdir(parents=True)
                path.write_text("spring.application.name=" + service.name + "\n")
                selections.append(
                    ServiceContext(
                        service.root, "spring", "default", (path.relative_to(root).as_posix(),), ()
                    )
                )
            records = [
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {"name": name},
                    "data": {"application.properties": "public.setting=known\n"},
                }
                for name in ("left", "right")
            ]
            records.extend(
                {
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {"name": app},
                    "spec": {
                        "volumes": [{"name": "settings", "configMap": {"name": resource}}],
                        "containers": [
                            {
                                "name": app,
                                "image": "registry/" + app,
                                "volumeMounts": [{"name": "settings", "mountPath": "/settings"}],
                            }
                        ],
                    },
                }
                for app, resource in (("api", "left"), ("worker", "right"))
            )
            path = root / "workloads.yaml"
            path.write_text(yaml.safe_dump_all(records))
            scenario = deployment_selections(root)[0]
            context = DeploymentContext(
                root, "scenario:" + scenario.id, "", (), tuple(selections), (), (), ()
            )
            bindings = {
                r.source: r.resource
                for r in contextual_relationships(root, services, context)
                if r.kind.value == "storage_binding"
            }
            self.assertNotEqual(bindings["api"], bindings["worker"])
            records[-1]["spec"]["volumes"][0]["configMap"]["name"] = "left"
            path.write_text(yaml.safe_dump_all(records))
            shared = {
                r.source: r.resource
                for r in contextual_relationships(root, services, context)
                if r.kind.value == "storage_binding"
            }
            self.assertEqual(shared["api"], shared["worker"])

    def test_recipe_build_arguments_feed_both_deployment_readers(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            pom = root / "pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "<argument>build</argument>",
                    "<argument>build</argument><argument>--build-arg</argument><argument>PROFILE=selected</argument>",
                )
            )
            (root / "docker/Dockerfile").write_text(
                "FROM java\nARG PROFILE=default\nENV SPRING_PROFILES_ACTIVE=$PROFILE\n"
                'ENTRYPOINT ["java"]\nCMD ["-jar", "/app.jar"]\n'
            )
            (root / "compose.yaml").write_text(
                'services: {http: {image: registry/api, command: ["-jar", "/override.jar"]}}'
            )
            (root / "pod.yaml").write_text(
                'apiVersion: v1\nkind: Pod\nmetadata: {name: api}\nspec: {containers: [{name: api, image: registry/api, args: ["-jar", "/override.jar"]}]}\n'
            )
            compose = read_compose(root).services[0]
            pod = read_kubernetes(root).workloads[0]
            self.assertEqual(dict(compose.environment)["SPRING_PROFILES_ACTIVE"], "selected")
            self.assertEqual(dict(pod.environment)["SPRING_PROFILES_ACTIVE"], "selected")
            self.assertNotIn("startup_override", pod.limits)
            self.assertNotIn("dockerfile_startup", pod.limits)
            self.assertFalse(compose.configuration_limits)
            path = root / "pod.yaml"
            path.write_text(
                path.read_text().replace(
                    'args: ["-jar", "/override.jar"]', 'command: ["sh", "launch.sh"]'
                )
            )
            self.assertIn("startup_override", read_kubernetes(root).workloads[0].limits)

    def test_conflicting_recipe_arguments_do_not_choose_one_profile(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            pom = root / "pom.xml"
            text = pom.read_text()
            config = text.split("<configuration>")[1].split("</configuration>")[0]
            pom.write_text(
                text.replace(
                    "</plugin>",
                    "<executions>"
                    + "".join(
                        "<execution><configuration>"
                        + config.replace(
                            "<argument>build</argument>",
                            f"<argument>build</argument><argument>--build-arg=PROFILE={p}</argument>",
                        )
                        + "</configuration></execution>"
                        for p in ("dev", "prod")
                    )
                    + "</executions></plugin>",
                )
            )
            (root / "compose.yaml").write_text("services: {http: {image: registry/api}}")
            self.assertIsNone(read_compose(root).services[0].root)

    def test_kubernetes_working_directory_overrides_declared_image_workdir(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            dockerfile = root / "docker/Dockerfile"
            dockerfile.write_text(dockerfile.read_text() + "WORKDIR /image\n")
            pod = root / "pod.yaml"
            pod.write_text(
                "apiVersion: v1\nkind: Pod\nmetadata: {name: api}\nspec: {containers: [{name: api, image: registry/api, workingDir: /override}]}\n"
            )
            self.assertEqual(read_kubernetes(root).workloads[0].working_directory, "/override")
            pod.write_text(pod.read_text().replace(", workingDir: /override", ""))
            self.assertEqual(read_kubernetes(root).workloads[0].working_directory, "/image")

    def test_ambiguous_kubernetes_image_does_not_pick_a_source_module(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "worker/pom.xml"
            path.write_text(
                path.read_text().replace(
                    "<artifactId>worker</artifactId>", "<artifactId>api</artifactId>"
                )
            )
            (root / "pod.yaml").write_text(
                "apiVersion: v1\nkind: Pod\nmetadata: {name: api}\nspec: {containers: [{name: api, image: registry/api}]}\n"
            )
            workload = read_kubernetes(root).workloads[0]
            self.assertIsNone(workload.application)
            self.assertIn("image_ownership_ambiguous", workload.limits)

    def test_kubernetes_ownership_defaults_and_source_fingerprints(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / "pod.yaml").write_text("""apiVersion: v1
kind: Pod
metadata: {name: api, labels: {app: api}}
spec:
  containers:
    - name: api
      image: registry/api
      ports: [{name: http, containerPort: 8080}]
---
apiVersion: v1
kind: Service
metadata: {name: api}
spec:
  selector: {app: api}
  ports: [{port: 80, targetPort: http}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: public}
spec:
  rules:
    - http:
        paths:
          - path: /api
            pathType: Prefix
            backend: {service: {name: api, port: {number: 80}}}
""")
            inventory = read_kubernetes(root)
            workload = inventory.workloads[0]
            self.assertEqual(workload.application, "api")
            self.assertEqual(workload.dockerfile, "docker/Dockerfile")
            self.assertEqual(dict(workload.environment)["SPRING_PROFILES_ACTIVE"], "docker")
            files = {i.path: i.sha256 for i in workload.inputs}
            self.assertTrue(
                {"pom.xml", "api/pom.xml", "docker/Dockerfile", "pod.yaml"} <= files.keys()
            )
            binding = inventory.services[0].ports[0]
            self.assertEqual(binding.applications, ("api",))
            self.assertFalse(binding.limits)
            self.assertEqual(inventory.ingresses[0].applications, ("api",))
            self.assertIn("docker/Dockerfile", {i.path for i in inventory.ingresses[0].inputs})
            dockerfile = root / "docker/Dockerfile"
            dockerfile.write_text(dockerfile.read_text().replace("=docker", "=changed"))
            updated = read_kubernetes(root).workloads[0]
            self.assertNotEqual(
                files["docker/Dockerfile"],
                {i.path: i.sha256 for i in updated.inputs}["docker/Dockerfile"],
            )

    def test_missing_kubernetes_import_does_not_revive_docker_defaults(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / "pod.yaml").write_text("""apiVersion: v1
kind: Pod
metadata: {name: api}
spec:
  containers:
    - name: api
      image: registry/api
      envFrom: [{configMapRef: {name: absent}}]
      env: [{name: OTHER, value: explicit}]
""")
            workload = read_kubernetes(root).workloads[0]
            self.assertIsNone(dict(workload.environment)["SPRING_PROFILES_ACTIVE"])
            self.assertEqual(dict(workload.environment)["OTHER"], "explicit")
            path = root / "pod.yaml"
            path.write_text(
                path.read_text().replace(
                    "configMapRef: {name: absent}", "prefix: DB_, configMapRef: {name: absent}"
                )
            )
            workload = read_kubernetes(root).workloads[0]
            self.assertEqual(dict(workload.environment)["SPRING_PROFILES_ACTIVE"], "docker")

    def fixture(self, root):
        (root / "pom.xml").write_text(
            """<project><groupId>example</groupId><artifactId>parent</artifactId><packaging>pom</packaging><version>1</version><properties><docker.image.prefix>registry</docker.image.prefix><container.executable>docker</container.executable></properties><profiles><profile><id>images</id><build><pluginManagement><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>${container.executable}</executable><workingDirectory>${docker.image.dockerfile.dir}</workingDirectory><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>${docker.image.prefix}/${project.artifactId}</argument><argument>.</argument></arguments></configuration></plugin></plugins></pluginManagement></build></profile></profiles></project>"""
        )
        for name in ("api", "worker"):
            module = root / name
            module.mkdir()
            (module / "pom.xml").write_text(
                f"""<project><parent><groupId>example</groupId><artifactId>parent</artifactId><version>1</version></parent><artifactId>{name}</artifactId><properties><docker.image.dockerfile.dir>${{basedir}}/../docker</docker.image.dockerfile.dir></properties></project>"""
            )
        (root / "docker").mkdir()
        (root / "docker" / "Dockerfile").write_text(
            'FROM java\nENV SPRING_PROFILES_ACTIVE=docker\nENTRYPOINT ["java", "Main"]\n'
        )

    def test_exact_image_recipe_binds_source_and_shared_dockerfile(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / "compose.yaml").write_text(
                "services: {http: {image: registry/api}, external: {image: other/api}}"
            )
            services = {s.name: s for s in read_compose(root).services}
            self.assertEqual(services["http"].root, "api")
            self.assertEqual(dict(services["http"].environment)["SPRING_PROFILES_ACTIVE"], "docker")
            self.assertIn("docker/Dockerfile", services["http"].inputs)
            self.assertIn("pom.xml", services["http"].inputs)
            self.assertIsNone(services["external"].root)

    def test_targeted_recipe_does_not_select_final_dockerfile_stage(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            pom = root / "pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "<argument>build</argument>",
                    "<argument>build</argument><argument>--target</argument><argument>builder</argument>",
                )
            )
            (root / "compose.yaml").write_text("services: {http: {image: registry/api}}")
            self.assertIsNone(read_compose(root).services[0].root)

    def test_no_fuzzy_or_ambiguous_image_binding(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            worker = root / "worker" / "pom.xml"
            worker.write_text(
                worker.read_text().replace(
                    "<artifactId>worker</artifactId>", "<artifactId>api</artifactId>"
                )
            )
            (root / "compose.yaml").write_text("services: {http: {image: registry/api:latest}}")
            service = read_compose(root).services[0]
            self.assertIsNone(service.root)
            self.assertIn("image_ownership", service.configuration_limits)
