from abc import abstractmethod

from orchestrator.core.analysis.context_validator import ContextValidator


class ContractAnalysisValidator(ContextValidator):
    """Base class for contract validations."""

    @property
    def name(self) -> str:
        return f"Contract Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """Specific name of the validator."""
