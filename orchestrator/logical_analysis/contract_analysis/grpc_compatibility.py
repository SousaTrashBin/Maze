"""Compare replicated RPC contracts, without inferring runtime client/server roles."""

from itertools import combinations
from pathlib import Path

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.protobuf import ProtoContract, ProtoService, extract_protobuf
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


def differences(
    left: ProtoContract, a: ProtoService, right: ProtoContract, b: ProtoService
) -> tuple[str, ...]:
    problems = []
    old = {m.name: m for m in a.methods}
    new = {m.name: m for m in b.methods}
    if old.keys() != new.keys():
        problems.append("RPC method sets differ")
    for name in old.keys() & new.keys():
        first, second = old[name], new[name]

        def normalize(kind: str, package: str) -> str:
            return kind.removeprefix(package + ".")

        if (normalize(first.request, left.package), normalize(first.response, left.package)) != (
            normalize(second.request, right.package),
            normalize(second.response, right.package),
        ):
            problems.append(f"RPC {name} request/response message types differ")
        if (first.request_stream, first.response_stream) != (
            second.request_stream,
            second.response_stream,
        ):
            problems.append(f"RPC {name} streaming modes differ")
    first_messages = {m.name: m for m in left.messages}
    second_messages = {m.name: m for m in right.messages}
    # Restrict message comparison to transitive RPC payloads, not unrelated schemas.
    reachable = set()
    pending = [
        kind.removeprefix(left.package + ".")
        for method in a.methods
        for kind in (method.request, method.response)
    ]
    pending += [
        kind.removeprefix(right.package + ".")
        for method in b.methods
        for kind in (method.request, method.response)
    ]
    while pending:
        name = pending.pop()
        if name in reachable:
            continue
        reachable.add(name)
        for contract, messages in ((left, first_messages), (right, second_messages)):
            if name in messages:
                pending.extend(
                    f.type.removeprefix(contract.package + ".")
                    for f in messages[name].fields
                    if f.type.removeprefix(contract.package + ".") in messages
                )
    for name in sorted(reachable):
        if name not in first_messages or name not in second_messages:
            problems.append(f"RPC payload message {name} is missing in one replica")
            continue
        first_fields = {f.number: f for f in first_messages[name].fields}
        second_fields = {f.number: f for f in second_messages[name].fields}
        if first_fields.keys() != second_fields.keys():
            problems.append(f"Message {name} field-number sets differ")
        for number in first_fields.keys() & second_fields.keys():
            first_field, second_field = first_fields[number], second_fields[number]
            if (first_field.type.removeprefix(left.package + "."), first_field.label) != (
                second_field.type.removeprefix(right.package + "."),
                second_field.label,
            ):
                problems.append(f"Message {name} field {number} type/cardinality differs")
    return tuple(problems)


class GrpcCompatibilityValidator(ContractAnalysisValidator):
    @property
    def specificity_name(self) -> str:
        return "GRPC Compatibility"

    @property
    def description(self) -> str:
        return "Compares supported replicated protobuf RPC schemas across services."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        cache = CURRENT_EXTRACTION.get()
        bundle = cache.protobuf if cache is not None and cache.target == target else None
        if bundle is None:
            bundle = extract_protobuf(target)
        replicas: dict[str, list[tuple[ProtoContract, ProtoService]]] = {}
        coverage = list(bundle.coverage)
        violations = []
        for contract in bundle.contracts:
            for rpc_service in contract.services:
                replicas.setdefault(f"{contract.package}.{rpc_service.name}", []).append(
                    (contract, rpc_service)
                )
        compared = 0
        for identity, schemas in sorted(replicas.items()):
            for (left, first), (right, second) in combinations(schemas, 2):
                if left.owner == right.owner:
                    continue
                compared += 1
                previous_messages = {m.name: m for m in left.messages}
                for message in right.messages:
                    previous_message = previous_messages.get(message.name)
                    if previous_message is None:
                        continue
                    previous_fields = {f.number: f for f in previous_message.fields}
                    for field in message.fields:
                        previous_field = previous_fields.get(field.number)
                        if previous_field is not None and previous_field.name != field.name:
                            coverage.append(
                                CoverageIssue(
                                    CoverageReason.UNKNOWN_SCHEMA,
                                    right.file,
                                    field.line,
                                    f"{identity} message {message.name} field {field.number} names differ; a wire-compatible rename cannot be distinguished from semantic number reuse.",
                                )
                            )
                for issue in differences(left, first, right, second):
                    violations.append(
                        Violation(
                            rule_id=RuleId.GRPC_COMPATIBILITY,
                            severity=Severity.WARNING,
                            file=right.file,
                            line_number=second.methods[0].line if second.methods else 1,
                            line_content=identity,
                            issue=f"{issue}: {identity} replicas in {left.owner} ({left.file}) and {right.owner}. Client/server roles are not inferred.",
                        )
                    )
        if not bundle.found:
            return ValidationResult(
                validator_name=self.name, skipped_reason="No existing protobuf contracts found."
            )
        if not compared:
            coverage.append(
                CoverageIssue(
                    CoverageReason.MISSING_CONTRACT,
                    ".",
                    1,
                    "No supported RPC contract has replicas in distinct discovered services; compatibility was not compared",
                )
            )
        return ValidationResult(
            validator_name=self.name,
            violations=tuple(violations),
            coverage=tuple(coverage),
            notes=(
                "Replica consistency checks cover a bounded proto3 subset; client/server bindings and directional wire compatibility are not inferred.",
            ),
        )
