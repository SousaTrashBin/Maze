"""Python HTTP evidence is AST-qualified, finite and never executed."""

import unittest

from orchestrator.core.communication.python_http import python_http
from orchestrator.core.discovery.services import Service


class PythonHttpTests(unittest.TestCase):
    def test_request_aliases_branches_shadowing_and_unknown_authority(self):
        source = """import urllib.request as http
from urllib.request import Request as R, urlopen as send
unused = "http://unused:9999"
def voucher(branch):
    if branch:
        url = "http://orders:8080/items"
    else:
        url = "http://other:8081/items"
    req = R(url)
    send(req)
def shadow(send):
    send("http://wrong:1234")
def unknown(authority):
    http.urlopen("http://" + authority + "/items")
"""
        facts = python_http({"voucher/server.py": source}, (Service("voucher", "voucher"),))
        self.assertEqual(
            {d.value for d in facts.destinations},
            {"http://orders:8080/items", "http://other:8081/items"},
        )
        self.assertTrue(all(d.line == 10 for d in facts.destinations))
        self.assertTrue(any(g.line == 14 for g in facts.coverage))
        self.assertTrue(any(g.line == 12 for g in facts.coverage))

    def test_class_methods_module_aliases_and_expansion_bounds(self):
        source = 'import urllib.request\nclass Voucher:\n    def request(self, condition):\n        url = "http://one:8080/" if condition else "http://two:8081/"\n        urllib.request.urlopen(urllib.request.Request(url=url))\ndef shadow(urllib):\n    urllib.request.urlopen("http://wrong:8080")\ndef unknown(condition, value):\n    if condition:\n        url = "http://one:8080/"\n    else:\n        url = value\n    urllib.request.urlopen(url)\n'
        facts = python_http({"voucher/server.py": source}, (Service("voucher", "voucher"),))
        self.assertEqual(len(facts.destinations), 2)
        self.assertTrue(any(g.line == 7 for g in facts.coverage))
        self.assertTrue(any(g.line == 13 for g in facts.coverage))
        branches = "\n".join(f'    if flag == {i}: url = "http://host{i}:8080/"' for i in range(9))
        overflow = (
            'import urllib.request\ndef f(flag):\n    url = "http://base:8080/"\n'
            + branches
            + "\n    urllib.request.urlopen(url)\n"
        )
        result = python_http({"voucher/server.py": overflow}, (Service("voucher", "voucher"),))
        self.assertFalse(result.destinations)
        self.assertTrue(result.coverage)

    def test_review_expression_scopes_and_mutations_never_prove_stale_urls(self):
        cases = {
            "lambda": 'from urllib.request import urlopen\nf = lambda urlopen: urlopen("http://wrong:8080/items")\n',
            "comprehension": 'from urllib.request import urlopen\n[urlopen("http://wrong:8080/items") for urlopen in callbacks]\n',
            "condition_assignment": 'from urllib.request import urlopen\ndef f(unknown):\n url="http://wrong:8080/items"\n if (url := unknown): pass\n urlopen(url)\n',
            "expression_assignment": 'from urllib.request import urlopen\ndef f(unknown):\n url="http://wrong:8080/items"\n (url := unknown)\n urlopen(url)\n',
            "global_writer": 'from urllib.request import urlopen\nurl="http://wrong:8080/items"\ndef f():\n urlopen(url)\ndef change(unknown):\n global url\n url=unknown\n',
        }
        for name, source in cases.items():
            with self.subTest(case=name):
                facts = python_http({"svc/app.py": source}, (Service("svc", "svc"),))
                self.assertFalse(facts.destinations)
                self.assertTrue(facts.coverage)
