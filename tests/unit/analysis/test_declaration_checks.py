"""Supporting declaration checks are model-only and never publish command values."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capture import capture
from orchestrator.core.discovery.declarations import declaration_facts
from orchestrator.core.discovery.services import Service
from orchestrator.logical_analysis.infrastructure.declarations import (
    CiDeclarationValidator,
    GatewayDeclarationValidator,
)
from tests.support.models import application_model


class DeclarationTests(unittest.IsolatedAsyncioTestCase):
    async def test_present_absent_unknown_and_secret_safe_model_only(self):
        cases = [
            (
                {
                    ".github/workflows/check.yml": "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo SECRET_CANARY\n",
                    "web/Dockerfile": "COPY nginx.conf /etc/nginx/nginx.conf\n",
                    "web/nginx.conf": "location / { proxy_pass http://backend:8080; }",
                },
                True,
                True,
            ),
            ({}, False, False),
            (
                {
                    ".gitlab-ci.yml": "include: https://external.invalid/ci.yml\n",
                    "web/nginx.conf": "location / { proxy_pass $upstream; }",
                },
                None,
                None,
            ),
            (
                {".github/workflows/bad.yml": "jobs: [", "deploy.yaml": "kind: Ingress\nspec: ["},
                None,
                None,
            ),
        ]
        for files, ci, gateway in cases:
            with self.subTest(files=list(files)):
                facts = declaration_facts(files, (), {}, None)
                model = application_model(
                    declarations=facts, services=(Service("web", "web"), Service("api", "api"))
                )
                with patch.object(Path, "open", side_effect=AssertionError("target access")):
                    results = [
                        await v.validate(model)
                        for v in (CiDeclarationValidator(), GatewayDeclarationValidator())
                    ]
                for result, state in zip(results, (ci, gateway), strict=True):
                    self.assertEqual(len(result.violations), int(state is False))
                    if state is True:
                        self.assertTrue(result.notes)
                    if state is None:
                        self.assertTrue(result.coverage)
                    self.assertNotIn("SECRET_CANARY", str(result.to_dict()))
                    self.assertNotIn("https://external.invalid", str(result.to_dict()))

    def test_workflow_capture_is_selective_and_fingerprinted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in (
                ".github/workflows/test.yml",
                ".github/workflows/test.yaml",
                ".github/workflows/README.md",
                ".github/workflows/nested/test.yml",
                ".github/secret.yml",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("jobs: {}")
            snapshot = capture(root)
            self.assertEqual(
                set(snapshot.files), {".github/workflows/test.yml", ".github/workflows/test.yaml"}
            )
            (root / ".github/workflows/test.yml").write_text("jobs: {changed: {}}")
            self.assertNotEqual(snapshot.fingerprint, capture(root).fingerprint)

    def test_gitlab_jenkins_and_composed_ci_keep_safe_witnesses(self):
        for file, text, external in (
            (".gitlab-ci.yml", "build:\n  script: echo SECRET_CANARY\n", False),
            (".gitlab-ci.yml", "include: remote.yml\nbuild:\n  script: echo SECRET_CANARY\n", True),
            (
                "Jenkinsfile",
                'pipeline { agent any stages { stage("test") { steps { sh "SECRET_CANARY" } } } }',
                False,
            ),
            (
                "Jenkinsfile",
                '@Library("SECRET_CANARY") _\npipeline { stages { stage("test") { steps { echo "ok" } } } }',
                True,
            ),
            (
                ".github/workflows/reuse.yml",
                "on: push\njobs:\n  external:\n    uses: organization/project/.github/workflows/run.yml@main\n",
                True,
            ),
        ):
            with self.subTest(file=file, external=external):
                fact = declaration_facts({file: text}, (), {}, None)[0]
                self.assertEqual(bool(fact.coverage), external)
                if not external or file != ".github/workflows/reuse.yml":
                    self.assertTrue(fact.witnesses)
                    self.assertEqual(fact.witnesses[0].file, file)
                self.assertNotIn("SECRET_CANARY", str(fact))
        for text in ("jobs: {}\njobs: {}", "not yaml: [", "jobs: []"):
            fact = declaration_facts({".github/workflows/test.yml": text}, (), {}, None)[0]
            self.assertFalse(fact.witnesses)
            self.assertTrue(fact.coverage)

    def test_gateway_sources_and_external_includes_keep_uncertainty(self):
        files = {
            "ingress.yaml": "apiVersion: networking.k8s.io/v1\nkind: Ingress\nspec:\n  defaultBackend:\n    service: {name: backend, port: {number: 80}}\n",
            "gateway/application.properties": "spring.cloud.gateway.routes[0].uri=http://backend:8080\n",
        }
        config = {
            "gateway": {
                "spring.cloud.gateway.routes[0].uri": "http://backend:8080",
                "spring.cloud.gateway.routes[0].predicates[0]": "Path=/api/**",
            }
        }
        fact = declaration_facts(files, (), config, None)[1]
        self.assertEqual({w.kind for w in fact.witnesses}, {"kubernetes-ingress", "spring-gateway"})
        self.assertTrue(fact.coverage)  # Ingress selection/controller is not established.
        fact = declaration_facts(
            {"nginx.conf": "include /outside/SECRET_CANARY.conf;"}, (), {}, None
        )[1]
        self.assertFalse(fact.witnesses)
        self.assertTrue(fact.coverage)
        self.assertNotIn("SECRET_CANARY", str(fact))

    def test_hosted_ci_formats_and_zuul_gateway_are_recognized(self):
        known = {
            # Spring Petclinic's pinned file: Travis runs the default Java build.
            ".travis.yml": "language: java\njdk: openjdk8\n",
            ".circleci/config.yml": "version: 2.1\njobs:\n  build:\n    steps:\n      - checkout\n      - run: mvn verify\n",
            "azure-pipelines.yml": "steps:\n  - script: mvn verify\n",
            "bitbucket-pipelines.yml": "pipelines:\n  default:\n    - step:\n        script:\n          - mvn verify\n",
            # CircleCI 1.0 (blog-microservices).
            "circle.yml": "machine:\n  java:\n    version: oraclejdk8\ndependencies:\n  post:\n    - ./build-all.sh\n",
        }
        for file, text in known.items():
            with self.subTest(file=file):
                fact = declaration_facts({file: text}, (), {}, None)[0]
                self.assertEqual(len(fact.witnesses), 1)
                self.assertFalse(fact.coverage)
        for file, text in {
            ".circleci/config.yml": "version: 2.1\norbs:\n  maven: circleci/maven@1\njobs:\n  b:\n    steps:\n      - run: mvn verify\n",
            "azure-pipelines.yml": "extends:\n  template: shared.yml\n",
            ".travis.yml": "dist: trusty\n",
        }.items():
            with self.subTest(external_or_unknown=file):
                fact = declaration_facts({file: text}, (), {}, None)[0]
                self.assertTrue(fact.coverage)
        gateway = (
            "package com.piggymetrics.gateway;\n\n"
            "import org.springframework.cloud.netflix.zuul.EnableZuulProxy;\n\n"
            "@SpringBootApplication\n@EnableZuulProxy\npublic class GatewayApplication {}\n"
        )
        files = {"gateway/src/main/java/GatewayApplication.java": gateway}
        fact = declaration_facts(files, (), {}, None)[1]
        self.assertEqual(
            [(w.file, w.line, w.kind) for w in fact.witnesses],
            [("gateway/src/main/java/GatewayApplication.java", 6, "zuul-gateway")],
        )
        commented = {
            "A.java": '// @EnableZuulProxy\n/* @EnableZuulServer */\nString s = "@EnableZuulProxy";\n'
        }
        self.assertFalse(declaration_facts(commented, (), {}, None)[1].witnesses)
        route_bean = (
            "import org.springframework.cloud.gateway.route.RouteLocator;\n"
            "import org.springframework.cloud.gateway.route.builder.RouteLocatorBuilder;\n"
            "@Configuration class Routes {\n"
            "  @Bean\n  public RouteLocator routes(RouteLocatorBuilder builder) {\n"
            '    return builder.routes().route(r -> r.path("/orders").uri("lb://orders")).build();\n'
            "  }\n}\n"
        )
        fact = declaration_facts({"G.java": route_bean}, (), {}, None)[1]
        self.assertEqual([(w.line, w.kind) for w in fact.witnesses], [(4, "spring-gateway-bean")])
        self.assertIn("route predicates", fact.coverage[0].detail)
        for text in (
            route_bean.replace("@Bean", "// @Bean"),
            route_bean.replace("org.springframework.cloud.gateway", "unrelated"),
            "/* @Bean RouteLocator routes() */ class A {}",
        ):
            with self.subTest(route_bean=text):
                self.assertFalse(declaration_facts({"G.java": text}, (), {}, None)[1].witnesses)

    def test_malformed_ci_commands_retain_uncertainty_even_with_valid_sibling(self):
        for file, text in (
            (
                ".github/workflows/test.yml",
                "on: push\njobs:\n  bad:\n    runs-on: ubuntu-latest\n    steps: [{run: null}]\n",
            ),
            (
                ".github/workflows/test.yml",
                "on: push\njobs:\n  bad:\n    runs-on: ubuntu-latest\n    steps: [{run: 42}]\n",
            ),
            (".gitlab-ci.yml", "bad: {script: []}\n"),
            (".gitlab-ci.yml", "bad: {script: null}\n"),
            (".gitlab-ci.yml", 'bad: {script: "echo first", script: null}\n'),
            (
                ".github/workflows/test.yml",
                'on: push\njobs:\n  bad:\n    runs-on: ubuntu-latest\n    steps: [{run: "echo first", run: null}]\n',
            ),
        ):
            with self.subTest(file=file, text=text):
                fact = declaration_facts({file: text}, (), {}, None)[0]
                self.assertFalse(fact.witnesses)
                self.assertTrue(fact.coverage)
                if file == ".gitlab-ci.yml":
                    mixed = text + 'good: {script: "echo safe"}\n'
                else:
                    mixed = (
                        text
                        + '  good:\n    runs-on: ubuntu-latest\n    steps: [{run: "echo safe"}]\n'
                    )
                fact = declaration_facts({file: mixed}, (), {}, None)[0]
                self.assertTrue(fact.witnesses)
                self.assertTrue(fact.coverage)


class GatewayApplicabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_service_applications_skip_gateway_review(self):
        from orchestrator.logical_analysis.infrastructure.declarations import (
            GatewayDeclarationValidator,
        )

        fact = declaration_facts({}, (), {}, None)[1]
        result = await GatewayDeclarationValidator().validate(
            application_model(declarations=(fact,), services=(Service("app", "."),))
        )
        self.assertFalse(result.violations)
        self.assertTrue(result.skipped_reason)
