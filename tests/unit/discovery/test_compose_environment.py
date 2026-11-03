"""Compose environment inputs are local, ordered and distinct from interpolation."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orchestrator.core.discovery.compose import read_compose


class ComposeEnvironmentTests(unittest.TestCase):
    def test_expansion_has_a_size_bound(self):
        from orchestrator.core.discovery.compose_environment import interpolate

        self.assertTrue(interpolate("${BIG}${BIG}", {"BIG": "x" * 65536}) is None)

    def test_invalid_environment_shapes_are_rejected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for field in ("environment", "env_file"):
                (root / "compose.yaml").write_text(
                    f"services: {{api: {{image: api, {field}: false}}}}"
                )
                with self.subTest(field=field), self.assertRaises(ValueError):
                    read_compose(root)

    def test_interpolation_operators_and_unsupported_expressions(self):
        from orchestrator.core.discovery.compose_environment import interpolate

        variables = {"EMPTY": "", "SET": "value", "UNKNOWN": None}
        for expression, expected in (
            ("${EMPTY:-fallback}", "fallback"),
            ("${EMPTY-fallback}", ""),
            ("${SET:+alternate}", "alternate"),
            ("${EMPTY:+alternate}", ""),
            ("${EMPTY+alternate}", "alternate"),
            ("${MISSING:?required}", None),
            ("${UNKNOWN:-fallback}", None),
            ("${MISSING:-${SET}}", "value"),
            ("${SET/unsupported}", None),
            ("$(not-a-command)", None),
        ):
            with self.subTest(expression=expression):
                self.assertEqual(interpolate(expression, variables), expected)

    def test_env_file_interpolation_sees_prior_files_and_project_overrides(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("PROJECT=project\n")
            (root / "first.env").write_text("EARLIER=one\n")
            (root / "last.env").write_text(
                "PROJECT=file\nSELECTED=${PROJECT}\nPRIOR=${EARLIER}\nINLINE=${EXPLICIT}\n"
            )
            (root / "compose.yaml").write_text(
                "services: {api: {image: api, env_file: [first.env, last.env], environment: {EXPLICIT: yes-value}}}"
            )
            values = dict(read_compose(root).services[0].environment)
            self.assertEqual(values["SELECTED"], "project")
            self.assertEqual(values["PRIOR"], "one")
            self.assertEqual(values["INLINE"], "yes-value")

    def test_unsupported_files_and_project_controls_fail_without_printing_values(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "compose.yaml").write_text(
                "services: {api: {image: api, env_file: settings.env}}"
            )
            (root / "settings.env").write_text("invalid sensitive-value\n")
            with self.assertRaises(ValueError) as caught:
                read_compose(root)
            self.assertNotIn("sensitive-value", str(caught.exception))
            (root / "settings.env").write_text("KEY=okay\n")
            (root / ".env").write_text("COMPOSE_FILE=other.yaml\n")
            with self.assertRaisesRegex(ValueError, "project-control"):
                read_compose(root)

    def test_dotenv_only_interpolates_and_environment_overrides_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("PROFILE=docker\nNOT_IN_CONTAINER=private\n")
            (root / "base.env").write_text("PROFILE=base\nFIRST=one\n")
            (root / "last.env").write_text("PROFILE=last\nFIRST=two\n")
            (root / "compose.yaml").write_text("""services:
  api:
    image: api
    env_file: [base.env, last.env]
    environment:
      PROFILE: ${PROFILE}
      MISSING: ${NO_INPUT}
""")
            with patch.dict(os.environ, {"NO_INPUT": "must-not-be-used"}):
                service = read_compose(root).services[0]
            self.assertEqual(dict(service.environment), {"FIRST": "two", "PROFILE": "docker"})
            self.assertEqual(service.unresolved_environment, ("MISSING",))
            self.assertNotIn("env_file", service.configuration_limits)
            self.assertEqual(set(service.inputs), {".env", "base.env", "last.env"})

    def test_unresolved_override_does_not_recover_lower_value(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "base.env").write_text("URL=http://old\nPROFILE=old\n")
            (root / "last.env").write_text("URL=${UNKNOWN}\n")
            (root / "compose.yaml").write_text("""services:
  api:
    image: api
    env_file: [base.env, last.env]
    environment: [PROFILE, EMPTY=]
""")
            service = read_compose(root).services[0]
            self.assertEqual(dict(service.environment), {"EMPTY": ""})
            self.assertEqual(set(service.unresolved_environment), {"PROFILE", "URL"})

    def test_quoted_literals_defaults_and_optional_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "settings.env").write_text("LITERAL='${NEVER}'\nMODE=${ABSENT:-dev}\nEMPTY=\n")
            (root / "compose.yaml").write_text("""services:
  api:
    image: api
    env_file:
      - settings.env
      - {path: absent.env, required: false}
    environment:
      CASH: $$VALUE
      MODE: ${UNSET-default}
""")
            service = read_compose(root).services[0]
            self.assertEqual(
                dict(service.environment),
                {"LITERAL": "${NEVER}", "MODE": "default", "EMPTY": "", "CASH": "$VALUE"},
            )

    def test_environment_files_cannot_escape_the_repository(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "compose.yaml").write_text(
                "services: {api: {image: api, env_file: ../outside.env}}"
            )
            with self.assertRaisesRegex(ValueError, "outside|escapes"):
                read_compose(root)
