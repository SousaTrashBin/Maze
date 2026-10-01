from abc import abstractmethod

from orchestrator.core.base_validator import BaseValidator


class GraphAnalysisValidator(BaseValidator):
    """
    Abstract base class for all Graph-related validations (Cyclic Dependencies,
    Message Chains, Bottlenecks).
    """

    @property
    def name(self) -> str:
        return f"Graph Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """
        The specific name of the graph validator (e.g., 'Cyclic Dependency').
        """
