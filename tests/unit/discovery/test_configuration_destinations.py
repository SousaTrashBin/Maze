"""Outbound configuration values keep semantic ownership and source sites."""

import unittest

from orchestrator.core.discovery.configuration_destinations import configuration_destinations
from orchestrator.core.discovery.services import Service


class ConfigurationDestinationsTests(unittest.TestCase):
    def test_nginx_and_kubernetes_keep_outbound_values_only(self):
        files = {
            "ui/Dockerfile": "FROM nginx\nCOPY nginx.conf /etc/nginx/nginx.conf\n",
            "ui/nginx.conf": "# proxy_pass http://comment:99;\nproxy_pass http://api:8080;\nproxy_pass http://$dynamic;\nlisten 8080;\n",
            "deployment/config.yaml": "kind: ConfigMap\nmetadata: {name: destinations}\ndata: {API: 'http://other:8081'}\n---\nkind: Pod\nmetadata: {name: worker}\nspec:\n  containers:\n  - name: worker\n    image: registry:5000/image\n    env: [{name: URL, value: 'http://api:8080'}, {name: API, valueFrom: {configMapKeyRef: {name: destinations, key: API}}}, {name: SECRET, valueFrom: {secretKeyRef: {name: private, key: URL}}}]\n    livenessProbe: {httpGet: {host: localhost, port: 8080}}\n",
        }
        result = configuration_destinations(files, (Service("ui", "ui"),))
        self.assertCountEqual(
            [d.value for d in result.destinations],
            ["http://other:8081", "http://api:8080", "http://api:8080"],
        )
        self.assertEqual(sum(d.kind == "nginx-routing" for d in result.destinations), 1)
        self.assertTrue(any("dynamic" in g.detail for g in result.coverage))
        self.assertTrue(any("ownership" in g.detail for g in result.coverage))
        self.assertFalse(any("private" in d.value for d in result.destinations))

    def test_nginx_comments_quotes_multiline_and_unused_strings(self):
        facts = configuration_destinations(
            {
                "ui/Dockerfile": "FROM nginx\nCOPY nginx.conf /etc/nginx/nginx.conf\n",
                "ui/nginx.conf": 'set $example "proxy_pass http://unused:8080;";\n# proxy_pass http://comment:8080;\nlocation / { proxy_pass\n "http://api:8080/#fragment"; }\nproxy_pass http://other:8081; proxy_pass http://adjacent:8082;\n',
            },
            (Service("ui", "ui"),),
        )
        self.assertEqual(
            [d.value for d in facts.destinations],
            ["http://api:8080/#fragment", "http://other:8081", "http://adjacent:8082"],
        )
        self.assertEqual([d.line for d in facts.destinations], [3, 5, 5])

    def test_configmap_namespace_and_directory_alternatives_never_merge(self):
        files = {
            "one/cm.yaml": "kind: ConfigMap\nmetadata: {name: urls, namespace: one}\ndata: {URL: 'http://one:8080'}\n",
            "two/cm.yaml": "kind: ConfigMap\nmetadata: {name: urls, namespace: two}\ndata: {URL: 'http://two:8080'}\n",
            "one/pod.yaml": "kind: Pod\nmetadata: {name: worker, namespace: two}\nspec: {containers: [{name: worker, envFrom: [{configMapRef: {name: urls}}]}]}\n",
        }
        facts = configuration_destinations(files, ())
        self.assertFalse(facts.destinations)
        self.assertTrue(facts.coverage)

    def test_stage_copy_does_not_bind_unrelated_local_nginx_configuration(self):
        facts = configuration_destinations(
            {
                "svc/Dockerfile": "FROM remote AS builder\nFROM nginx\nCOPY --from=builder nginx.conf /etc/nginx/nginx.conf\n",
                "svc/nginx.conf": "proxy_pass http://unused:8080;",
            },
            (Service("svc", "svc"),),
        )
        self.assertFalse(facts.destinations)
        self.assertTrue(facts.coverage)
