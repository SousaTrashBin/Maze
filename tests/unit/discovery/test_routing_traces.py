"""Routing facts require selected ownership and actual listener configuration."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.communication import routing
from orchestrator.core.communication.routing import bind_route, nginx_locations
from orchestrator.core.discovery.deployment import DeploymentContext, ServiceContext
from orchestrator.core.discovery.dockerfile import read_dockerfile
from orchestrator.core.discovery.kubernetes import (
    KubernetesInventory,
    KubernetesServiceBinding,
    KubernetesWorkload,
)
from orchestrator.core.discovery.kubernetes_ports import PortTarget, ServicePortBinding
from orchestrator.core.discovery.services import Service


class RoutingTraceTests(unittest.TestCase):
    def setUp(self):
        self.files = {
            "proxy/nginx.conf": "location = /api { proxy_method GET; proxy_pass http://api:80/items; }",
            "app.yaml": "kind: Pod\nmetadata: {name: api}\nports: [{containerPort: 8080}]",
            "api/application.properties": "server.port=8080",
        }
        self.selection = ServiceContext(
            "api", "spring", "prod", ("api/application.properties",), (("SERVER_PORT", None),)
        )
        self.context = DeploymentContext(Path("."), "prod", "", (), (self.selection,), ())
        self.workload = KubernetesWorkload(
            "pod/api/api",
            "prod",
            "default",
            "Pod",
            "api",
            "api",
            "app.yaml",
            "example/api",
            (),
            (),
            (),
            (),
            application="api",
            ownership_origin="recipe",
        )
        self.binding = KubernetesServiceBinding(
            "prod",
            "default",
            "api",
            "app.yaml",
            (self.workload.id,),
            ("api",),
            (),
            (
                ServicePortBinding(
                    80,
                    "http",
                    "TCP",
                    (PortTarget(self.workload.id, 8080, "api"),),
                    ("api",),
                    (),
                    "web",
                ),
            ),
        )
        self.inventory = KubernetesInventory((self.workload,), (self.binding,))

    def trace(self, **kwargs):
        location = nginx_locations(self.files)[0]
        return bind_route(
            location,
            kwargs.get("inventory", self.inventory),
            kwargs.get("context", self.context),
            (Service("api", "api"),),
            {"api": kwargs.get("config", {"server.port": "8080", "maze.selected-context": "true"})},
            self.files,
        )

    def test_exact_literal_route_has_owned_listener_and_ordered_witnesses(self):
        trace = self.trace()
        self.assertEqual(
            ("api", "/items", "GET", 8080, 8080),
            (trace.provider, trace.path, trace.method, trace.target_port, trace.listener_port),
        )
        self.assertFalse(trace.limits)
        self.assertEqual(
            ("nginx", "service", "workload", "listener"), tuple(h.kind for h in trace.hops)
        )
        self.assertFalse(trace.path_partial)

    def test_unknown_listener_and_namespace_ambiguity_stay_coverage(self):
        self.assertIn("listener_unresolved", self.trace(config={}).limits)
        self.assertIn(
            "listener_unresolved",
            self.trace(
                context=replace(self.context, services=(replace(self.selection, environment=()),))
            ).limits,
        )
        other = replace(self.binding, namespace="other")
        self.assertIn(
            "service_ambiguous",
            self.trace(inventory=replace(self.inventory, services=(self.binding, other))).limits,
        )
        self.assertIn(
            "ownership_unresolved",
            self.trace(
                inventory=replace(
                    self.inventory, workloads=(replace(self.workload, application=None),)
                )
            ).limits,
        )

    def test_prefix_and_rewrite_limits_are_explicit(self):
        self.files["proxy/nginx.conf"] = "location /api/ { proxy_pass http://api:80/items/; }"
        trace = self.trace()
        self.assertTrue(trace.path_partial)
        self.assertIsNone(trace.method)
        self.files["proxy/nginx.conf"] = (
            "location ~ /api/ { rewrite ^ /unsafe; proxy_pass http://api:80/items; }"
        )
        self.assertIn("nginx_location_unsupported", self.trace().limits)

    def test_only_effective_final_stage_nginx_copy_can_complete_route(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "nginx.conf").write_text("active")
            (root / "unused.conf").write_text("discarded")
            dockerfile = root / "Dockerfile"
            dockerfile.write_text(
                "FROM nginx AS discarded\nCOPY unused.conf /etc/nginx/conf.d/default.conf\nFROM nginx\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\n"
            )
            facts = read_dockerfile(root, dockerfile)
            self.assertTrue(routing.effective_nginx_copy(facts, "nginx.conf"))
            self.assertFalse(routing.effective_nginx_copy(facts, "unused.conf"))
            dockerfile.write_text(
                "FROM nginx\nCOPY unused.conf /etc/nginx/conf.d/default.conf\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\n"
            )
            facts = read_dockerfile(root, dockerfile)
            self.assertTrue(routing.effective_nginx_copy(facts, "nginx.conf"))
            self.assertFalse(routing.effective_nginx_copy(facts, "unused.conf"))

    def test_listener_property_witnesses_exclude_flow_siblings_and_comments(self):
        for file, text in (
            ("application.yaml", "server: {port: 8080, password: PRIVATE_CANARY}\n"),
            ("application.yml", "server.port: 8080\npassword: PRIVATE_CANARY\n"),
            ("application.properties", "server.port=8080 # PRIVATE_CANARY\n"),
        ):
            with self.subTest(file=file):
                sources = routing._witness({file: text}, file, "server.port", "listener")
                self.assertTrue(sources)
                self.assertIn("8080", str(sources))
                self.assertNotIn("PRIVATE_CANARY", str(sources))

    def test_opaque_final_stage_run_cannot_prove_effective_configuration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "nginx.conf").write_text("active")
            dockerfile = root / "Dockerfile"
            dockerfile.write_text(
                "FROM nginx\nCOPY nginx.conf /etc/nginx/conf.d/default.conf\nRUN some-config-transform\n"
            )
            self.assertFalse(
                routing.effective_nginx_copy(read_dockerfile(root, dockerfile), "nginx.conf")
            )
