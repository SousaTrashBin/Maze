"""Real selected Kubernetes ingestion binds routing without target execution."""

import json
import os
import shutil
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.results import AnalysisReport
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import FIXTURES


class DeploymentRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_named_ingress_port_listener_and_provider_path(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary) / "source"
            shutil.copytree(FIXTURES / "preparation/maven/spring", root)
            pom = root / "api/pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "</project>",
                    "<build><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>docker</executable><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>example/api</argument><argument>.</argument></arguments></configuration></plugin></plugins></build></project>",
                )
            )
            (root / "api/Dockerfile").write_text(
                'FROM java\nENTRYPOINT ["java", "Main"]\nEXPOSE 9090\n'
            )
            resources = root / "api/src/main/resources"
            resources.mkdir(parents=True, exist_ok=True)
            (resources / "application-inactive.properties").write_text("server.port=9091\n")
            test_resources = root / "api/src/test/resources"
            test_resources.mkdir(parents=True, exist_ok=True)
            (test_resources / "application.properties").write_text("benchmark.test-only=true\n")
            (root / "app.yaml").write_text("""apiVersion: v1
kind: Pod
metadata: {name: api, labels: {app: api}}
spec:
  containers:
    - name: api
      image: example/api
      env: [{name: SERVER_PORT, value: "8080"}, {name: DB_PASSWORD, value: "ROUTING_SIBLING_SECRET"}]
      ports: [{name: http, containerPort: 8080}]
---
apiVersion: v1
kind: Service
metadata: {name: api}
spec:
  selector: {app: api}
  ports: [{name: web, port: 80, targetPort: http}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: entry}
spec:
  rules:
    - host: api.example.test
      http:
        paths:
          - path: /missing
            pathType: Exact
            backend: {service: {name: api, port: {name: web}}}
""")
            model = await captured_model(root)
            self.assertFalse(model.extraction_failure)
            self.assertNotIn("benchmark.test-only", model.configuration["api"])
            self.assertEqual(1, len(model.routing))
            trace = model.routing[0]
            self.assertEqual((), trace.limits)
            self.assertEqual((8080, 8080), (trace.target_port, trace.listener_port))
            self.assertIsNone(trace.method)
            result = await RestCompatibilityValidator().validate(model)
            self.assertEqual([RuleId.REST_ROUTE], [f.rule_id for f in result.violations])
            self.assertNotIn("ROUTING_SIBLING_SECRET", str(model.routing))
            self.assertNotIn("ROUTING_SIBLING_SECRET", json.dumps(result.to_dict()))
            for view in ReportView:
                stream = StringIO()
                TextReporter(view=view).render(AnalysisReport((result,)), stream=stream)
                self.assertNotIn("ROUTING_SIBLING_SECRET", stream.getvalue())
                self.assertNotIn(
                    "ROUTING_SIBLING_SECRET",
                    MarkdownReporter().render(AnalysisReport((result,)), view),
                )
            self.assertFalse(model.edges)
            self.assertFalse(list(root.rglob("*.class")))
            proxy = root / "proxy"
            proxy.mkdir()
            (proxy / "pom.xml").write_text(
                pom.read_text()
                .replace("<artifactId>api</artifactId>", "<artifactId>proxy</artifactId>")
                .replace("example/api", "example/proxy")
            )
            (proxy / "Dockerfile").write_text(
                "FROM nginx\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\n"
            )
            (proxy / "nginx.conf").write_text(
                "location = /public { proxy_method POST; proxy_pass http://api:80/api/v1/hello; }\n"
            )
            manifest = root / "app.yaml"
            manifest.write_text(
                manifest.read_text()
                + "\n---\napiVersion: v1\nkind: Pod\nmetadata: {name: proxy}\nspec: {containers: [{name: proxy, image: example/proxy}]}\n"
            )
            model = await captured_model(root)
            nginx = next(t for t in model.routing if t.file.endswith(".conf"))
            self.assertEqual((), nginx.limits)
            result = await RestCompatibilityValidator().validate(model)
            self.assertIn(RuleId.REST_METHOD, [f.rule_id for f in result.violations])
            self.assertFalse(model.edges)

            (proxy / "Dockerfile").write_text(
                "FROM nginx AS discarded\nCOPY unused.conf /etc/nginx/conf.d/default.conf\nFROM nginx\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\n"
            )
            (proxy / "nginx.conf").write_text(
                "location = /public { proxy_method GET; proxy_pass http://api:80/api/v1/hello; }\n"
            )
            (proxy / "unused.conf").write_text(
                "location = /never-deployed { proxy_method POST; proxy_pass http://api:80/api/v1/hello; }\n"
            )
            model = await captured_model(root)
            active = next(t for t in model.routing if t.file == "proxy/nginx.conf")
            discarded = next(t for t in model.routing if t.file == "proxy/unused.conf")
            self.assertEqual((), active.limits)
            self.assertIn("nginx_effective_configuration_unresolved", discarded.limits)
            result = await RestCompatibilityValidator().validate(model)
            self.assertFalse([f for f in result.violations if f.file == "proxy/unused.conf"])
            self.assertTrue(any(c.file == "proxy/unused.conf" for c in result.coverage))
