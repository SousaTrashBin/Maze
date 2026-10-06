"""Bounded Kafka bindings from AST facts and default configuration, never broker I/O."""

import re
from dataclasses import dataclass

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_facts import JavaMessage
from orchestrator.core.resolution import PROPERTY_PLACEHOLDER


@dataclass(frozen=True, slots=True)
class MessagingLink:
    source: str
    destination: str | None
    file: str
    line: int


@dataclass(frozen=True, slots=True)
class MessagingExtraction:
    links: tuple[MessagingLink, ...]
    coverage: tuple[CoverageIssue, ...]


@dataclass(frozen=True, slots=True)
class _Binding:
    fact: JavaMessage
    brokers: tuple[str, ...]
    topic: str


def _resolve(value: str | None, config: dict[str, str]) -> str | None:
    if value is None:
        return None
    for _ in range(10):
        expanded = PROPERTY_PLACEHOLDER.sub(
            lambda m: config.get(m[1], m[2] if m[2] is not None else m[0]), value
        )
        if expanded == value:
            break
        value = expanded
    return None if any(token in value for token in ("${", "#{")) else value.strip()


def _brokers(value: str | None, config: dict[str, str]) -> tuple[str, ...] | None:
    resolved = _resolve(value, config)
    if not resolved:
        return None
    brokers = []
    for item in resolved.split(","):
        match = re.fullmatch(r"([\w.-]+):(\d+)", item.strip())
        if not match or not 1 <= int(match[2]) <= 65535:
            return None
        host = match[1].lower()
        if host in {"localhost", "0.0.0.0"} or host.startswith("127."):
            return None
        brokers.append(f"{host}:{int(match[2])}")
    return tuple(sorted(set(brokers)))


def _properties(
    fact: JavaMessage, name: str, config: dict[str, str]
) -> tuple[str | None, str | None]:
    if fact.framework == "spring":
        side = "producer" if fact.role == "producer" else "consumer"
        broker = config.get(
            f"spring.kafka.{side}.bootstrap-servers", config.get("spring.kafka.bootstrap-servers")
        )
        if any(
            key in config
            for key in (
                "spring.kafka.properties.bootstrap.servers",
                f"spring.kafka.{side}.properties.bootstrap.servers",
                "spring.kafka.properties[bootstrap.servers]",
                f"spring.kafka.{side}.properties[bootstrap.servers]",
            )
        ):
            return None, None  # Native Kafka map overrides need their own precedence model.
        topic = config.get("spring.kafka.template.default-topic") if name == "@default" else name
        return broker, topic
    side = "outgoing" if fact.role == "producer" else "incoming"
    prefix = f"mp.messaging.{side}.{name}."
    if _resolve(config.get(prefix + "connector"), config) != "smallrye-kafka":
        return None, None
    if any(key in config for key in (prefix + "topics", prefix + "pattern")):
        return None, None
    if "mp.messaging.connector.smallrye-kafka.bootstrap.servers" in config:
        return None, None  # Connector-wide precedence is outside this bounded model.
    return (
        config.get(prefix + "bootstrap.servers", config.get("kafka.bootstrap.servers")),
        config.get(prefix + "topic", name),
    )


def bind_messages(
    facts: tuple[JavaMessage, ...], configs: dict[str, dict[str, str]]
) -> MessagingExtraction:
    """Match declared Kafka endpoints; fan-out edges express possible delivery only."""
    bindings: list[_Binding] = []
    coverage: list[CoverageIssue] = []
    links: list[MessagingLink] = []
    custom = {fact.service for fact in facts if fact.framework == "spring-custom"}

    def uncovered(fact: JavaMessage, reason: CoverageReason, detail: str) -> None:
        coverage.append(CoverageIssue(reason, fact.file, fact.line, detail))
        # Unknown producers or consumers may connect changed local services.
        links.append(MessagingLink(fact.service, None, fact.file, fact.line))

    for fact in facts:
        if (
            fact.limits
            or fact.framework == "unsupported"
            or (fact.framework == "spring" and fact.service in custom)
        ):
            uncovered(
                fact,
                CoverageReason.UNSUPPORTED,
                "; ".join(fact.limits)
                or "Custom Spring Kafka bean-to-broker binding is unsupported.",
            )
            continue
        config = configs[fact.service]
        if not fact.names:
            uncovered(
                fact,
                CoverageReason.DYNAMIC_DESTINATION,
                "Messaging channel/topic expression is unresolved.",
            )
            continue
        for name in fact.names:
            channel = _resolve(name, config)
            if not channel:
                uncovered(
                    fact,
                    CoverageReason.DYNAMIC_DESTINATION,
                    "Messaging channel/topic expression is unresolved.",
                )
                continue
            broker, topic = _properties(fact, channel, config)
            brokers = _brokers(broker, config)
            topic = _resolve(topic, config)
            if (
                brokers is None
                or topic is None
                or not re.fullmatch(r"[\w.-]+", topic)
                or topic in {".", ".."}
            ):
                uncovered(
                    fact,
                    CoverageReason.DYNAMIC_DESTINATION,
                    "Kafka binding requires an explicit supported connector, non-local broker set and literal topic; defaults, profiles, overrides and expressions may remain unresolved.",
                )
                continue
            bindings.append(_Binding(fact, brokers, topic))
    for binding in bindings:
        counterparts = [
            other
            for other in bindings
            if other.fact.role != binding.fact.role
            and other.brokers == binding.brokers
            and other.topic == binding.topic
        ]
        if not counterparts:
            uncovered(
                binding.fact,
                CoverageReason.MISSING_CONTRACT,
                "No matching local Kafka producer/consumer with the same declared broker set and topic; external or unsupported peers are possible.",
            )
        elif binding.fact.role == "producer":
            links.extend(
                MessagingLink(
                    binding.fact.service, other.fact.service, binding.fact.file, binding.fact.line
                )
                for other in counterparts
                if other.fact.service != binding.fact.service
            )
    return MessagingExtraction(tuple(dict.fromkeys(links)), tuple(dict.fromkeys(coverage)))
