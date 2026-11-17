"""Deterministic presentation groups; no policy or analysis changes."""

from dataclasses import dataclass
from enum import StrEnum

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, Violation
from orchestrator.core.rules import RuleId, rule_definition


class ReportView(StrEnum):
    OVERVIEW = "overview"
    DETAILED = "detailed"
    DEBUG = "debug"


@dataclass(frozen=True, slots=True)
class IssueGroup:
    check_id: str
    validator_name: str
    severity: Severity
    identity: tuple[str, ...]
    title: str
    categories: tuple[str, ...]
    entities: tuple[ReportEntity, ...]
    findings: tuple[Violation, ...]


def finding_order(finding: Violation) -> tuple[str, int, str, str, str, tuple[str, ...], str, str]:
    return (
        finding.file,
        finding.line_number,
        finding.rule_id or "",
        finding.issue,
        finding.line_content,
        finding.details,
        finding.tool_message or "",
        finding.severity.value,
    )


def overview_category(group: IssueGroup) -> str:
    if group.check_id == LogicalCheckId.HARDCODED_ENDPOINTS:
        return "Destination inventory"
    if group.check_id.startswith("contract."):
        return "Contract and correctness concerns"
    return "Architecture and protection concerns"


def _destination_site(finding: Violation) -> tuple[str, str, str, str]:
    evidence = finding.presentation
    assert evidence is not None and evidence.identity is not None
    identity = evidence.identity
    return (finding.file, str(finding.line_number), identity[2], identity[4])


def _replica_method_group(evidence: FindingPresentation) -> tuple[str, ...]:
    labels = ("RPC service", "Reference service", "Compared service", "RPC method", "Comparison")
    values = []
    for label in labels:
        matches = {entity.value for entity in evidence.entities if entity.label == label}
        if len(matches) != 1 or not (value := next(iter(matches))):
            return ()
        values.append(value)
    rpc, reference, compared, method, comparison = values
    if comparison != "replica; client/server roles unresolved" or evidence.identity != (
        "replica",
        reference,
        compared,
        method,
    ):
        return ()
    return ("overview-grpc-method", rpc, reference, compared)


def issue_groups(report: AnalysisReport, *, overview: bool = False) -> tuple[IssueGroup, ...]:
    """Only explicitly structured identities may combine findings.

    Older/custom findings remain singleton groups, even if they share a file or
    message. Overview graph groups retain every underlying finding. Severity and
    check identity are always separate. No top-N limit.
    """
    groups = []
    for result in report.results:
        buckets: dict[tuple[Severity, tuple[str, ...]], list[Violation]] = {}
        alternatives: dict[tuple[str, str, str, str], set[str]] = {}
        if overview and result.check_id == LogicalCheckId.HARDCODED_ENDPOINTS:
            for finding in result.violations:
                evidence = finding.presentation
                if evidence and evidence.identity and len(evidence.identity) == 5:
                    alternatives.setdefault(_destination_site(finding), set()).add(
                        evidence.identity[3]
                    )
        for index, finding in enumerate(sorted(result.violations, key=finding_order)):
            evidence = finding.presentation
            identity = (
                ("structured", *evidence.identity)
                if evidence and evidence.identity is not None
                else ("singleton", *map(str, finding_order(finding)), str(index))
            )
            if overview and evidence and evidence.identity:
                if (
                    result.check_id == LogicalCheckId.GRPC_COMPATIBILITY
                    and finding.rule_id == RuleId.GRPC_METHOD
                    and (replica := _replica_method_group(evidence))
                ):
                    identity = replica
                elif (
                    result.check_id == LogicalCheckId.REST_COMPATIBILITY
                    and len(evidence.identity) == 6
                    and ReportEntity("Evidence", "conditional destination/path candidate")
                    in evidence.entities
                    and len(sites := [e.value for e in evidence.entities if e.label == "Call site"])
                    == 1
                    and not sites[0].endswith(":0")
                ):
                    identity = (
                        "overview-rest-candidate",
                        evidence.identity[0],
                        sites[0],
                        evidence.identity[2],
                        evidence.category,
                    )
                elif (
                    result.check_id == LogicalCheckId.HARDCODED_ENDPOINTS
                    and len(evidence.identity) == 5
                ):
                    owners = tuple(
                        sorted(
                            {
                                e.value
                                for e in evidence.entities
                                if e.label in {"Service", "Consumer", "Source owner"}
                            }
                        )
                    )
                    identity = (
                        "overview-destination",
                        owners[0] if len(owners) == 1 else finding.file,
                        evidence.identity[4],
                        *sorted(alternatives[_destination_site(finding)]),
                    )
                elif (
                    result.check_id == LogicalCheckId.MESSAGE_CHAINS
                    and finding.rule_id == RuleId.CHAIN
                ):
                    identity = ("overview-chain", evidence.identity[0])
                elif result.check_id == LogicalCheckId.HUBLIKE_DEPENDENCY and finding.rule_id in {
                    RuleId.FAN_IN,
                    RuleId.FAN_OUT,
                }:
                    identity = ("overview-hub", evidence.identity[0])
            buckets.setdefault((finding.severity, identity), []).append(finding)
        for (severity, identity), findings in buckets.items():
            evidence = findings[0].presentation
            groups.append(
                IssueGroup(
                    result.check_id or result.validator_name,
                    result.validator_name,
                    severity,
                    identity,
                    evidence.title if evidence else findings[0].issue,
                    tuple(
                        sorted(
                            {
                                f.presentation.category
                                if f.presentation
                                else f.rule_id or result.check_id or "finding"
                                for f in findings
                            }
                        )
                    ),
                    tuple(
                        sorted(
                            {
                                entity
                                for f in findings
                                if f.presentation
                                for entity in f.presentation.entities
                            },
                            key=lambda e: (e.label, e.value),
                        )
                    ),
                    tuple(findings),
                )
            )
    rank = {severity: index for index, severity in enumerate(Severity)}
    return tuple(
        sorted(
            groups,
            key=lambda g: (
                rank[g.severity],
                (
                    {
                        "Contract and correctness concerns": 0,
                        "Architecture and protection concerns": 1,
                        "Destination inventory": 2,
                    }[overview_category(g)]
                    if overview
                    else 0
                ),
                min(rule_definition(f.rule_id or "").priority for f in g.findings),
                tuple(sorted({f.rule_id or "" for f in g.findings})),
                g.check_id,
                g.identity,
            ),
        )
    )
