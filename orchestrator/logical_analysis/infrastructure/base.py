from abc import abstractmethod

from orchestrator.core.analysis.base_validator import BaseValidator


class InfraAnalysisValidator(BaseValidator):
    """
    Abstract base class for all Infrastructure-related validations.
    """

    @property
    def name(self) -> str:
        return f"Infrastructure Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """
        The specific name of the infrastructure validator (e.g., 'Hardcoded Endpoints').
        """
