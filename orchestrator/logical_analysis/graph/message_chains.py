from dataclasses import replace

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.operation_flow import Flow, OperationFlow
from orchestrator.core.communication.topology import call_graph
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.graph.base import GraphAnalysisValidator, edge_evidence


class MessageChainsValidator(GraphAnalysisValidator):
    check_id = LogicalCheckId.MESSAGE_CHAINS

    """
    Concrete Validator to detect the Message Chains bad smell.
    Uses NetworkX to find simple paths that reach a configurable service count.
    """

    MAX_FINDINGS = 1000
    MAX_EXPANSIONS = 100_000

    def __init__(self, chain_length: int = 4) -> None:
        if chain_length < 2:
            raise ValueError("chain_length must be >= 2")
        self.chain_length = chain_length

    @property
    def specificity_name(self) -> str:
        return "Message Chains"

    @property
    def description(self) -> str:
        return "Detects dependency paths reaching a configurable service count."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        violations = []
        coverage = []
        graph = call_graph(model)
        unique_chains = set()
        expansions = 0
        truncated = False
        for source in sorted(graph.nodes):
            stack: list[tuple[str, ...]] = [(source,)]
            while stack:
                expansions += 1
                if expansions > self.MAX_EXPANSIONS:
                    truncated = True
                    break
                path = stack.pop()
                if len(path) == self.chain_length:
                    unique_chains.add(path)
                    if len(unique_chains) >= self.MAX_FINDINGS:
                        break
                    continue
                for successor in sorted(graph.successors(path[-1])):
                    if successor not in path:
                        stack.append((*path, successor))
            if len(unique_chains) >= self.MAX_FINDINGS or truncated:
                break
        maximal_chains = [" -> ".join(path) for path in sorted(unique_chains)]
        if len(unique_chains) >= self.MAX_FINDINGS or truncated:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    0,
                    "Chain search budget reached; additional chains may exist.",
                )
            )
            violations.append(
                Violation(
                    rule_id=RuleId.CHAIN_BUDGET,
                    severity=Severity.WARNING,
                    file="Topology Graph",
                    line_number=0,
                    line_content=f"{len(unique_chains)} chain witnesses",
                    issue="Chain search budget reached; additional chains may exist.",
                )
            )
        evidence_for = edge_evidence(model)
        flows = OperationFlow(model)
        disproved = 0
        for path, chain_str in zip(sorted(unique_chains), maximal_chains, strict=True):
            checked = flows.check(path)
            if checked.flow is Flow.NO_FLOW:
                disproved += 1
                continue
            sources, evidence = evidence_for(zip(path[:-1], path[1:], strict=True))
            flow_entity = (
                ReportEntity("Operation flow", " ; ".join(checked.witness), checked.witness)
                if checked.flow is Flow.FLOWS
                else ReportEntity("Operation flow", f"unverified: {checked.reason}")
            )
            violations.append(
                Violation(
                    rule_id=RuleId.CHAIN,
                    severity=Severity.WARNING,
                    file="Topology Graph",
                    line_number=0,
                    line_content=chain_str,
                    presentation=FindingPresentation(
                        identity=path,
                        title="Message-chain dependency candidate",
                        category="dependency path",
                        sources=sources,
                        entities=(
                            ReportEntity("Dependency path", " → ".join(path)),
                            ReportEntity("Threshold", str(self.chain_length)),
                            flow_entity,
                            *evidence,
                        ),
                    ),
                    issue=f"Message-chain candidate: dependency path includes {self.chain_length} services (configured threshold). Execution order, latency and failure propagation are unknown.",
                )
            )
        result = self.graph_result(graph, violations, additional_coverage=tuple(coverage))
        if disproved:
            result = replace(
                result,
                notes=(
                    *result.notes,
                    f"{disproved} dependency paths were not reported: source facts show that no "
                    "handler reached from one hop makes the next call.",
                ),
            )
        return result
