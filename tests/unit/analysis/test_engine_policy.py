"""Research defaults must remain explicit and preserve native comparison controls."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.cli.arguments import parse_options
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.pipeline.cli import parser


class EnginePolicyTests(unittest.TestCase):
    def test_both_clis_default_to_research_and_auto_contract_selection(self):
        with TemporaryDirectory() as directory:
            options = parse_options(["--target", directory, "--all"])
            staged = parser().parse_args(
                ["prepare", "--target", directory, "--output", directory + "-out"]
            )
            self.assertIs(options.extraction_mode, ExtractionMode.RESEARCH)
            self.assertIs(options.contract_source, ContractSource.AUTO)
            self.assertIs(staged.extraction_mode, ExtractionMode.RESEARCH)
            self.assertIs(staged.contract_source, ContractSource.AUTO)
            cache = ExtractionCache(Path(directory))
            self.assertTrue(cache.architecture_enabled)

    def test_native_mode_disables_architecture_and_conflicting_alias_fails(self):
        with TemporaryDirectory() as directory:
            options = parse_options(["--target", directory, "--all", "--extraction-mode", "native"])
            self.assertIs(options.extraction_mode, ExtractionMode.NATIVE)
            self.assertFalse(
                ExtractionCache(
                    Path(directory), extraction_mode=ExtractionMode.NATIVE
                ).architecture_enabled
            )
            with self.assertRaises(SystemExit):
                parse_options(
                    ["--target", directory, "--all", "--extraction-mode", "native", "--code2dfd"]
                )
